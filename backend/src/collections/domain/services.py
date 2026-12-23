"""Collection service: create, read, update, list, children, ancestors, move, delete, recover.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Hierarchy, Access, API).

Rules this module keeps:

* Every decision is made by the one access rule over rows read from the table. Index data picks
  candidates and nothing more.
* A caller who cannot see a collection gets ``COLLECTION_NOT_FOUND``, never a 403, so existence
  does not leak. A caller who can see it but lacks the level gets 403.
* A row changes only through a conditional write. ``parent_id`` is the truth of the hierarchy;
  ``path`` is derived and is never read to decide a cycle.
* The service publishes nothing. Events leave through the relay that reads the table stream.
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from domain.access import (
    CALLER_SERVICE,
    CALLER_TEAM,
    CALLER_USER,
    Access,
    Caller,
    build_chain,
    can_delete,
    can_edit,
    can_read,
    can_write_contents,
    decide,
    visible,
)
from domain.defaults import LIBRARY_TYPE_IDS, NoCounts, NoFavorites, NoPurgeScheduler, logger
from domain.errors import (
    CollectionNotFoundError,
    CollectionQuotaExceededError,
    CollectionStateError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    HierarchyCycleError,
    InvalidPageTokenError,
    MaxDepthExceededError,
    NotTeamMemberError,
    VersionConflictError,
)
from domain.metadata_validation import MetadataValidator
from domain.models import (
    MAX_DESCRIPTION_LENGTH,
    MAX_METADATA_BYTES,
    MAX_NAME_LENGTH,
    MAX_PATH_DEPTH,
    SOFT_DELETE_RETENTION_DAYS,
    Collection,
    CollectionType,
    Grant,
    GranteeKind,
    GrantLevel,
    Grants,
    Owner,
    OwnerKind,
)
from domain.ports import (
    CollectionCounter,
    CollectionSearcher,
    CollectionStore,
    Counts,
    CountsProvider,
    FavoriteLookup,
    ListQuery,
    PurgeScheduler,
    SubtreeDepth,
    TypeLookup,
)

from shared_utilities.exceptions import ForbiddenError
from shared_utilities.id_utils import new_id

#: Follow-up candidate pages one list request may read when access filtering rejects rows.
MAX_FOLLOW_UP_PAGES = 4
#: Candidates asked of the index per page.
CANDIDATE_PAGE_SIZE = 100
#: Largest page a caller may ask for.
MAX_LIST_LIMIT = 100
#: Metric recorded when a create is refused for the per-tenant quota.
QUOTA_EXCEEDED_METRIC = "CollectionQuotaExceeded"
#: How often a move re-evaluates when its destination changes underneath it.
MAX_MOVE_ATTEMPTS = 3
#: Follow-up child pages one children request may read when access filtering rejects rows.
MAX_CHILD_PAGES = 4
#: Index reads one orphan page may take to fill itself (stale candidates are dropped), and the
#: seconds it may spend on them. Whichever runs out first ends the page; the cursor resumes.
_ORPHAN_READS = 40
_ORPHAN_SECONDS = 6.0

SORTS = frozenset({"name", "-name", "createdAt", "-createdAt", "updatedAt", "-updatedAt"})


@dataclass(frozen=True)
class Resolved:
    """A collection with the caller's access to it and the ancestors the decision used."""

    collection: Collection
    access: Access
    #: Ancestors nearest first, as far as they could be read.
    ancestors: list[Collection] = field(default_factory=list)


@dataclass(frozen=True)
class ListPage:
    items: list[Resolved]
    next_cursor: str | None = None


# --- cursors ---


def encode_cursor(position: list[Any] | tuple[Any, ...]) -> str:
    raw = json.dumps(list(position), separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> list[Any] | None:
    """The index position a cursor stands for.

    A cursor only chooses where the next page starts; every row it leads to is access-checked,
    so a forged one cannot widen access. A malformed one is a 400.
    """
    if not cursor:
        return None
    try:
        decoded = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, UnicodeError) as exc:
        raise InvalidPageTokenError() from exc
    if (
        not isinstance(decoded, list)
        or not decoded
        or len(decoded) > 4
        or not all(isinstance(v, str | int | float) and not isinstance(v, bool) for v in decoded)
    ):
        raise InvalidPageTokenError()
    return decoded


# --- validation ---


#: C0 and C1 control characters, DEL, and the bidirectional override and isolate characters
#: (U+202A to U+202E, U+2066 to U+2069), which can make a name read as something else.
_FORBIDDEN_TEXT = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
#: A description is free text: it may also hold line breaks and tabs.
_FORBIDDEN_DESCRIPTION = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]"
)


def validate_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise CollectionValidationError("name must not be empty", field="name")
    name = name.strip()
    if _FORBIDDEN_TEXT.search(name):
        raise CollectionValidationError(
            "name must not contain control or text-direction characters",
            error_code="INVALID_CHARACTERS",
            field="name",
        )
    if len(name) > MAX_NAME_LENGTH:
        raise CollectionValidationError(
            f"name must be at most {MAX_NAME_LENGTH} characters", field="name"
        )
    return name


def validate_description(description: Any) -> str:
    if not isinstance(description, str):
        raise CollectionValidationError("description must be text", field="description")
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise CollectionValidationError(
            f"description must be at most {MAX_DESCRIPTION_LENGTH} characters",
            field="description",
        )
    if _FORBIDDEN_DESCRIPTION.search(description):
        raise CollectionValidationError(
            "description must not contain control or text-direction characters",
            error_code="INVALID_CHARACTERS",
            field="description",
        )
    return description


def validate_metadata(metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        raise CollectionValidationError("metadata must be an object", field="metadata")
    size = len(json.dumps(metadata, separators=(",", ":"), ensure_ascii=False).encode())
    if size > MAX_METADATA_BYTES:
        raise CollectionValidationError(
            f"metadata must be at most {MAX_METADATA_BYTES} bytes",
            error_code="METADATA_TOO_LARGE",
            field="metadata",
        )
    return metadata


class CollectionService:
    """The collection use cases for one tenant."""

    def __init__(
        self,
        store: CollectionStore,
        *,
        tenant_id: str,
        searcher: CollectionSearcher,
        subtree_depth: SubtreeDepth,
        types: TypeLookup,
        metadata_validator: MetadataValidator,
        scheduler: PurgeScheduler | None = None,
        counts: CountsProvider | None = None,
        favorites: FavoriteLookup | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        id_factory: Callable[[], str] = new_id,
        tenant_wide_allowed: bool = False,
        collection_counter: CollectionCounter | None = None,
        max_collections: Callable[[], int] | None = None,
        record_metric: Callable[[str], None] | None = None,
        library_enabled: Callable[[str], bool] | None = None,
    ) -> None:
        self._library_enabled = library_enabled
        self._collection_counter = collection_counter
        self._max_collections = max_collections
        self._record_metric = record_metric or (lambda _name: None)
        self._store = store
        self._tenant_id = tenant_id
        self._searcher = searcher
        self._subtree_depth = subtree_depth
        self._types = types
        self._metadata = metadata_validator
        self._scheduler = scheduler or NoPurgeScheduler()
        self._counts = counts or NoCounts()
        self._favorites = favorites or NoFavorites()
        self._clock = clock
        self._new_id = id_factory
        #: The tenant setting; tenant-wide grants count only when it is on. The container reads it.
        self._tenant_wide_allowed = tenant_wide_allowed

    @property
    def store(self) -> CollectionStore:
        """The collection store, for services that write beside this one (grants)."""
        return self._store

    @property
    def tenant_wide_allowed(self) -> bool:
        return self._tenant_wide_allowed

    @property
    def now(self) -> datetime:
        return self._clock()

    # --- access ---

    def _decide(
        self, caller: Caller, collection: Collection, ancestors: list[Collection]
    ) -> Access:
        return decide(
            caller,
            collection,
            ancestors,
            self._clock(),
            tenant_wide_allowed=self._tenant_wide_allowed,
        )

    def _check_caller(self, caller: Caller) -> None:
        if not caller.user_id or caller.tenant_id != self._tenant_id:
            raise ForbiddenError("Caller does not belong to this tenant")

    def load(self, caller: Caller, collection_id: str) -> Resolved:
        """The collection and the caller's access, from the table (strongly consistent).

        Raises ``CollectionNotFoundError`` when the row is missing or the caller cannot see it.
        """
        self._check_caller(caller)
        collection = self._store.get(collection_id)
        if collection is None:
            raise CollectionNotFoundError()
        rows = self._store.get_many(collection.path) if collection.path else {}
        ancestors = build_chain(collection, rows)
        access = self._decide(caller, collection, ancestors)
        if not visible(access):
            raise CollectionNotFoundError()
        return Resolved(collection, access, ancestors)

    @staticmethod
    def _listed(access: Access, include_deleted: bool) -> bool:
        """Whether a list shows the collection: one the caller can read, or, when deleted
        ones were asked for, a deleted one the caller may recover (nobody else sees it)."""
        return can_read(access) or (include_deleted and access.deleted and visible(access))

    def resolve_many(
        self, caller: Caller, collection_ids: list[str], *, include_deleted: bool = False
    ) -> dict[str, Resolved]:
        """Collections among ``collection_ids`` that exist and are readable, with their access.

        ``include_deleted`` also keeps a deleted one, or one under a deleted one, for a
        caller who may recover it. Two batch reads of table rows: the candidates, then the
        ancestors named by their paths that are not among them.
        """
        rows = self._store.get_many(collection_ids)
        missing = list({p for c in rows.values() for p in c.path} - rows.keys())
        extra = self._store.get_many(missing) if missing else {}
        known = {**extra, **rows}
        out: dict[str, Resolved] = {}
        for collection_id in collection_ids:
            collection = rows.get(collection_id)
            if collection is None or collection_id in out:
                continue
            ancestors = build_chain(collection, known)
            access = self._decide(caller, collection, ancestors)
            if self._listed(access, include_deleted):
                out[collection_id] = Resolved(collection, access, ancestors)
        return out

    @staticmethod
    def _need(allowed: bool, action: str) -> None:
        if not allowed:
            raise ForbiddenError(f"Not allowed to {action} this collection")

    @staticmethod
    def _require_active(resolved: Resolved) -> None:
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")

    # --- create ---

    def _owner(self, caller: Caller, requested: Owner | None) -> Owner:
        tenant_owner = Owner(kind=OwnerKind.TENANT, id=self._tenant_id)
        if requested is None:
            # A pipeline acting as itself is nobody's: the tenant owns what it makes. One
            # acting as its run-as team makes it for that team.
            if caller.kind == CALLER_SERVICE:
                return tenant_owner
            if caller.kind == CALLER_TEAM:
                return Owner(kind=OwnerKind.TEAM, id=caller.acting_team_id or "")
            return Owner(kind=OwnerKind.USER, id=caller.user_id)
        if requested.kind is OwnerKind.USER:
            # A team or service caller's id is not a user id, so it never names itself here.
            if (
                caller.kind != CALLER_USER or requested.id != caller.user_id
            ) and not caller.is_tenant_admin:
                raise ForbiddenError("Only a tenant admin can create a collection for another user")
        elif requested.kind is OwnerKind.TEAM:
            if requested.id not in caller.team_ids and not caller.is_tenant_admin:
                raise NotTeamMemberError()
        elif caller.kind == CALLER_SERVICE:
            return tenant_owner
        elif not caller.is_tenant_admin:
            raise ForbiddenError("Only a tenant admin can create a tenant-owned collection")
        return requested

    def create(
        self,
        caller: Caller,
        *,
        name: str,
        description: str = "",
        parent_id: str | None = None,
        type_id: str = "default",
        metadata: dict[str, Any] | None = None,
        owner: Owner | None = None,
    ) -> Resolved:
        """Create a collection, under ``parent_id`` when given.

        The caller needs ``contributor`` on the parent. The path is the parent's path plus the
        parent. Sibling names are not unique.
        """
        self._check_caller(caller)
        name = validate_name(name)
        description = validate_description(description)
        metadata = validate_metadata(metadata or {})
        collection_type = self._types.get(self._tenant_id, type_id)
        if collection_type is None:
            raise CollectionTypeNotFoundError()
        if (
            self._library_enabled is not None
            and type_id in LIBRARY_TYPE_IDS
            and not self._library_enabled(type_id)
        ):
            # Hidden from the type list, and refused here with the flag named, so a stale
            # client cannot create a library the tenant has not enabled.
            raise CollectionValidationError(
                f"The '{type_id}' library is not enabled for this tenant; "
                f"turn on the {type_id} library in Settings first",
                field="typeId",
            )
        block_version = self._metadata.validate(self._tenant_id, collection_type, metadata)
        owner = self._owner(caller, owner)

        path: list[str] = []
        ancestors: list[Collection] = []
        if parent_id:
            parent = self.load(caller, parent_id)
            if parent.access.deleted:
                raise CollectionStateError("Parent collection is deleted", "PARENT_DELETED")
            self._need(can_write_contents(parent.access), "add collections under")
            path = [*parent.collection.path, parent.collection.collection_id]
            if len(path) >= MAX_PATH_DEPTH:
                raise MaxDepthExceededError(f"Collections nest at most {MAX_PATH_DEPTH} levels")
            ancestors = [parent.collection, *parent.ancestors]

        self._check_quota()

        collection = Collection(
            tenant_id=self._tenant_id,
            collection_id=self._new_id(),
            name=name,
            description=description,
            owner=owner,
            parent_id=parent_id or None,
            path=path,
            type_id=collection_type.type_id,
            metadata=metadata,
            block_version=block_version,
            grants=self._initial_grants(caller),
            created_by=caller.user_id,
            updated_by=caller.user_id,
        )
        created = self._store.create(collection)
        return Resolved(created, self._decide(caller, created, ancestors), ancestors)

    def _initial_grants(self, caller: Caller) -> Grants:
        """The grants a new collection starts with.

        A pipeline acting as itself reaches only collections shared with everyone, so what it
        creates is shared with everyone, as editor: otherwise its next step could not find the
        collection it just made. With tenant-wide sharing turned off there is nothing such a
        pipeline can reach, so the create is refused rather than leaving a collection nobody
        but a tenant admin can see.
        """
        if caller.kind != CALLER_SERVICE:
            return Grants()
        if not self._tenant_wide_allowed:
            raise CollectionValidationError(
                "Tenant-wide sharing is turned off for this tenant, so a pipeline acting as "
                "itself cannot create a collection. Give the pipeline a run-as user or team.",
                error_code="TENANT_WIDE_DISABLED",
            )
        grant = Grant(
            grantee_kind=GranteeKind.TENANT,
            grantee_id=self._tenant_id,
            level=GrantLevel.EDITOR,
            granted_by=caller.user_id,
        )
        return Grants(tenant={self._tenant_id: grant})

    def _check_quota(self) -> None:
        """Refuse a create when the tenant is at ``collections.max_per_tenant``.

        A soft quota against runaway creation, not a billing limit: the count comes from the
        collections index, which lags the table by about a second, so a burst of concurrent
        creates can overshoot slightly. A count that cannot be read lets the create through
        (the quota never turns an index outage into a create outage).
        """
        if self._collection_counter is None or self._max_collections is None:
            return
        limit = self._max_collections()
        current = self._collection_counter.count(self._tenant_id)
        if current is not None and current >= limit:
            self._record_metric(QUOTA_EXCEEDED_METRIC)
            logger.warning(
                "Collection quota reached",
                extra={"tenant_id": self._tenant_id, "count": current, "limit": limit},
            )
            raise CollectionQuotaExceededError(limit)

    # --- read ---

    def get(self, caller: Caller, collection_id: str) -> Resolved:
        return self.load(caller, collection_id)

    # --- update ---

    def update(
        self,
        caller: Caller,
        collection_id: str,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Resolved:
        """Change name, description or metadata if the row is still at ``expected_version``."""
        resolved = self.load(caller, collection_id)
        self._require_active(resolved)
        self._need(can_edit(resolved.access), "edit")
        changes: dict[str, Any] = {}
        if name is not None:
            changes["name"] = validate_name(name)
        if description is not None:
            changes["description"] = validate_description(description)
        if metadata is not None:
            changes["metadata"] = validate_metadata(metadata)
        if not changes:
            raise CollectionValidationError("Nothing to change")
        if resolved.collection.version != expected_version:
            raise VersionConflictError()
        if metadata is not None:
            # Against the newest live major of the type's block.
            block_version = self._metadata.validate(
                self._tenant_id, self._type_of(resolved.collection), changes["metadata"]
            )
            if block_version:
                changes["block_version"] = block_version
        updated = self._store.update(
            collection_id,
            expected_version=expected_version,
            changes=changes,
            updated_by=caller.user_id,
        )
        return Resolved(updated, resolved.access, resolved.ancestors)

    def _type_of(self, collection: Collection) -> CollectionType:
        found = self._types.get(self._tenant_id, collection.type_id)
        if found is None:
            raise CollectionTypeNotFoundError()
        return found

    # --- list ---

    def list(
        self,
        caller: Caller,
        *,
        parent_id: str | None = None,
        root_only: bool = False,
        owner_id: str | None = None,
        type_id: str | None = None,
        search: str | None = None,
        favorite: bool = False,
        include_deleted: bool = False,
        sort: str = "-updatedAt",
        limit: int = 50,
        cursor: str | None = None,
    ) -> ListPage:
        """Collections the caller can read, filtered and sorted by the collections index.

        ``include_deleted`` adds the deleted collections the caller may recover, and what is
        under them. The index returns candidates. Each is re-read from the table and decided by the access
        rule, so a stale or forged index document can only be dropped, never trusted. When
        filtering leaves a page short, up to ``MAX_FOLLOW_UP_PAGES`` more candidate pages are read.
        There is no scan fallback: a page that stays short returns a cursor.
        """
        self._check_caller(caller)
        if sort not in SORTS:
            raise CollectionValidationError(f"sort must be one of {sorted(SORTS)}", field="sort")
        if parent_id and root_only:
            raise CollectionValidationError("parentId and rootOnly cannot be combined")
        limit = max(1, min(limit, MAX_LIST_LIMIT))
        ids: tuple[str, ...] | None = None
        if favorite:
            ids = tuple(self._favorites.collection_ids(self._tenant_id, caller.user_id))
            if not ids:
                return ListPage([])
        query = ListQuery(
            parent_id=parent_id or None,
            root_only=root_only,
            owner_id=owner_id or None,
            type_id=type_id or None,
            search=(search or "").strip() or None,
            ids=ids,
            sort=sort,
            include_deleted=include_deleted,
        )
        after = decode_cursor(cursor)
        size = min(CANDIDATE_PAGE_SIZE, max(limit * 2, 20))
        items: list[Resolved] = []
        seen: set[str] = set()
        more = False
        for _ in range(MAX_FOLLOW_UP_PAGES):
            hits = self._searcher.search(self._tenant_id, query, size=size, after=after)
            if not hits:
                after, more = None, False
                break
            readable = self.resolve_many(
                caller, [h.collection_id for h in hits], include_deleted=include_deleted
            )
            stopped_early = False
            for position, hit in enumerate(hits):
                after = list(hit.sort)
                resolved = readable.get(hit.collection_id)
                if resolved is not None and hit.collection_id not in seen:
                    seen.add(hit.collection_id)
                    items.append(resolved)
                if len(items) >= limit:
                    stopped_early = position < len(hits) - 1
                    break
            index_has_more = len(hits) >= size
            more = stopped_early or index_has_more
            if len(items) >= limit or not index_has_more:
                break
        return ListPage(items, encode_cursor(after) if more and after else None)

    # --- children and ancestors ---

    def children(
        self,
        caller: Caller,
        collection_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
        include_deleted: bool = False,
    ) -> ListPage:
        """Direct children by name, from the by-parent index (rows carry the grants).

        The caller must be able to read the parent. Each child is decided with its own grants and
        inheritance switch, and one the caller cannot read is left out. ``include_deleted``
        also lists the deleted children the caller may recover, and the children of a deleted
        parent the caller may recover.
        """
        parent = self.load(caller, collection_id)
        if not self._listed(parent.access, include_deleted):
            raise CollectionNotFoundError()
        limit = max(1, min(limit, MAX_LIST_LIMIT))
        chain = [parent.collection, *parent.ancestors]
        items: list[Resolved] = []
        token = cursor or None
        for _ in range(MAX_CHILD_PAGES):
            page = self._store.list_children(
                collection_id,
                limit=limit - len(items),
                token=token,
                include_deleted=include_deleted,
            )
            for child in page.items:
                access = self._decide(caller, child, chain)
                if self._listed(access, include_deleted):
                    items.append(Resolved(child, access, chain))
            token = page.next_token
            if token is None or len(items) >= limit:
                break
        return ListPage(items, token)

    def ancestors(self, caller: Caller, collection_id: str) -> list[Resolved]:
        """The ancestors the caller can read, root first. Others are left out, never named."""
        resolved = self.load(caller, collection_id)
        out: list[Resolved] = []
        chain = resolved.ancestors
        for index, ancestor in enumerate(chain):
            above = chain[index + 1 :]
            access = self._decide(caller, ancestor, above)
            if can_read(access):
                out.append(Resolved(ancestor, access, above))
        out.reverse()
        return out

    # --- delete and recover ---

    def delete(self, caller: Caller, collection_id: str) -> Resolved:
        """Soft-delete this collection only (it becomes the root of a deleted subtree).

        Descendants stay as they are: a collection is effectively deleted when it or an ancestor
        is. The purge schedule is created first, so a failure leaves nothing deleted; a schedule
        left by a delete that then loses a race is harmless, because the purge worker re-reads
        the root and exits when it is not deleted.
        """
        resolved = self.load(caller, collection_id)
        self._need(can_delete(resolved.access), "delete")
        if resolved.access.deleted:
            message = (
                "Collection is already deleted"
                if resolved.collection.deleted_at
                else "A collection above this one is deleted; recover that one instead"
            )
            raise CollectionStateError(message, error_code="COLLECTION_ALREADY_DELETED")
        run_at = self._clock() + timedelta(days=SOFT_DELETE_RETENTION_DAYS)
        self._scheduler.schedule(self._tenant_id, collection_id, run_at)
        deleted = self._store.soft_delete(collection_id, deleted_by=caller.user_id)
        return Resolved(
            deleted, self._decide(caller, deleted, resolved.ancestors), resolved.ancestors
        )

    def recover(self, caller: Caller, collection_id: str) -> Resolved:
        """Recover a deleted root, unless an ancestor is deleted too (``PARENT_DELETED``)."""
        resolved = self.load(caller, collection_id)
        self._need(can_delete(resolved.access), "recover")
        if resolved.collection.status.value != "deleted":
            raise CollectionStateError(
                "Collection is not deleted", error_code="COLLECTION_NOT_DELETED"
            )
        if any(a.status.value == "deleted" for a in resolved.ancestors):
            raise CollectionStateError(
                "An ancestor of this collection is deleted; recover it first",
                error_code="PARENT_DELETED",
            )
        recovered = self._store.recover(collection_id, recovered_by=caller.user_id)
        try:
            self._scheduler.cancel(self._tenant_id, collection_id)
        except Exception:  # noqa: BLE001 - a leftover schedule is harmless: the worker exits on an active root
            logger.warning(
                "Could not cancel the purge schedule", extra={"collection_id": collection_id}
            )
        return Resolved(
            recovered, self._decide(caller, recovered, resolved.ancestors), resolved.ancestors
        )

    # --- orphaned collections (tenant admin) ---

    def _require_admin(self, caller: Caller) -> None:
        self._check_caller(caller)
        if not caller.is_tenant_admin:
            raise ForbiddenError("Only a tenant admin can manage orphaned collections")

    def orphaned(self, caller: Caller, *, limit: int = 50, cursor: str | None = None) -> ListPage:
        """Collections the tenant owns (their user or team is gone), by the ``by-owner`` index.

        The index only names candidates; every row is read from the table and a collection that
        is no longer tenant-owned is dropped. The index is read again until the page is full or
        the index is done, at most ``_ORPHAN_READS`` reads or ``_ORPHAN_SECONDS`` seconds. A page
        can still come back short with a cursor when the index holds a long run of stale
        candidates, so a client pages until the cursor is ``None``.
        """
        self._require_admin(caller)
        if limit < 1 or limit > MAX_LIST_LIMIT:
            raise CollectionValidationError(
                f"limit must be between 1 and {MAX_LIST_LIMIT}", field="limit"
            )
        owner = Owner(kind=OwnerKind.TENANT, id=self._tenant_id)
        items: list[Resolved] = []
        token = cursor or None
        deadline = time.monotonic() + _ORPHAN_SECONDS
        for _ in range(_ORPHAN_READS):
            # Ask only for what is still missing, so the page never overflows ``limit`` and
            # the returned token never skips a candidate.
            page = self._store.list_by_owner(owner, limit=limit - len(items), token=token)
            resolved = self.resolve_many(caller, page.items)
            items.extend(r for r in resolved.values() if r.collection.owner == owner)
            token = page.next_token
            if token is None or len(items) >= limit or time.monotonic() >= deadline:
                break
        return ListPage(items, token)

    def reassign(self, caller: Caller, collection_id: str, owner: Owner) -> Resolved:
        """Give an orphaned collection to a user or a team (``reason`` ``reassign``).

        The write is guarded by the tenant owner it was read with, so two admins reassigning at
        once cannot both win, and a collection someone already owns is refused
        (``NOT_ORPHANED``). The target's existence is the admin's to get right: Collections has
        no directory of its own.
        """
        self._require_admin(caller)
        if owner.kind is OwnerKind.TENANT or not owner.id.strip() or len(owner.id) > 128:
            raise CollectionValidationError(
                "owner must be a user or a team with an id", field="owner"
            )
        resolved = self.load(caller, collection_id)
        tenant_owner = Owner(kind=OwnerKind.TENANT, id=self._tenant_id)
        if resolved.collection.owner != tenant_owner:
            raise CollectionStateError(
                "Collection is not orphaned", error_code="COLLECTION_NOT_ORPHANED"
            )
        try:
            updated = self._store.change_owner(
                collection_id,
                owner,
                updated_by=caller.user_id,
                expected_owner=tenant_owner,
                reason="reassign",
            )
        except VersionConflictError:
            raise CollectionStateError(
                "Collection is not orphaned", error_code="COLLECTION_NOT_ORPHANED"
            ) from None
        return Resolved(
            updated, self._decide(caller, updated, resolved.ancestors), resolved.ancestors
        )

    # --- move ---

    def _destination(
        self, caller: Caller, collection_id: str, destination_id: str
    ) -> tuple[list[str], dict[str, int], list[Collection]]:
        """Validate a destination: the new path, the guard versions and the destination's chain.

        Walks ``parent_id`` from the destination to the root, one consistent read per level,
        comparing each id to the moved collection. That is the cycle check; ``path`` is not read.
        """
        if destination_id == collection_id:
            raise HierarchyCycleError()
        chain: list[Collection] = []
        seen: set[str] = set()
        current: str | None = destination_id
        while current is not None:
            if current == collection_id or current in seen:
                raise HierarchyCycleError()
            if len(chain) >= MAX_PATH_DEPTH:
                raise MaxDepthExceededError(f"Collections nest at most {MAX_PATH_DEPTH} levels")
            row = self._store.get(current)
            if row is None:
                raise CollectionNotFoundError(
                    "Destination collection not found"
                    if not chain
                    else "An ancestor of the destination is missing"
                )
            seen.add(current)
            chain.append(row)
            current = row.parent_id
        destination, ancestors = chain[0], chain[1:]
        access = self._decide(caller, destination, ancestors)
        if not visible(access):
            raise CollectionNotFoundError("Destination collection not found")
        if access.deleted or any(c.status.value == "deleted" for c in chain):
            raise CollectionStateError("Destination collection is deleted", "PARENT_DELETED")
        if not can_write_contents(access):
            raise ForbiddenError("Not allowed to add collections under the destination")
        path = [c.collection_id for c in reversed(chain)]
        if len(path) >= MAX_PATH_DEPTH:
            raise MaxDepthExceededError(f"Collections nest at most {MAX_PATH_DEPTH} levels")
        return path, {c.collection_id: c.version for c in chain}, chain

    def destination_chain(
        self, caller: Caller, collection_id: str, destination_id: str
    ) -> list[Collection]:
        """The destination and its ancestors, nearest first, if ``caller`` may move into it.

        The same checks a move makes (cycle, depth, deleted, ``contributor``), with no write.
        """
        return self._destination(caller, collection_id, destination_id)[2]

    def move(
        self,
        caller: Caller,
        collection_id: str,
        *,
        parent_id: str | None,
        expected_version: int,
    ) -> Resolved:
        """Re-parent a collection (``parent_id`` ``None`` moves it to the root).

        Needs ``edit`` on the collection and ``contributor`` on the destination. The row changes
        at once; descendants' paths are rewritten by the path worker after ``CollectionMoved``,
        never here. The write is one transaction that also checks the version of the destination
        and each of its ancestors, so two moves that would close a cycle between them cannot
        both commit. The loser re-reads and meets ``HIERARCHY_CYCLE``.
        """
        parent_id = parent_id or None
        for _ in range(MAX_MOVE_ATTEMPTS):
            resolved = self.load(caller, collection_id)
            self._require_active(resolved)
            self._need(can_edit(resolved.access), "move")
            collection = resolved.collection
            if collection.version != expected_version:
                raise VersionConflictError()
            if parent_id == collection.parent_id:
                return resolved
            if parent_id is None:
                path: list[str] = []
                guards: dict[str, int] = {}
                chain: list[Collection] = []
            else:
                path, guards, chain = self._destination(caller, collection_id, parent_id)
            self._check_subtree_depth(collection, path)
            try:
                moved = self._store.move(
                    collection_id,
                    expected_version=expected_version,
                    parent_id=parent_id,
                    path=path,
                    updated_by=caller.user_id,
                    guards=guards or None,
                )
            except VersionConflictError:
                current = self._store.get(collection_id)
                if current is None:
                    raise CollectionNotFoundError() from None
                if current.version != expected_version:
                    raise
                continue  # the destination changed: look again
            return Resolved(moved, self._decide(caller, moved, chain), chain)
        raise VersionConflictError("The destination kept changing; try again")

    def _check_subtree_depth(self, collection: Collection, new_path: list[str]) -> None:
        """Refuse a move that would put a descendant at or past the safety depth.

        The deepest path in the subtree comes from the collections index, so it lags the table
        by about a second. A descendant created in that window is caught when the path worker
        rewrites it and it would pass the limit; the limit is a safety bound, not a quota.
        """
        old_length = len(collection.path)
        deepest = self._subtree_depth.max_path_length(self._tenant_id, collection.collection_id)
        deepest = max(deepest or old_length, old_length)
        if deepest - old_length + len(new_path) >= MAX_PATH_DEPTH:
            raise MaxDepthExceededError(f"Collections nest at most {MAX_PATH_DEPTH} levels")

    # --- counts ---

    def counts_for(self, items: list[Resolved]) -> dict[str, Counts]:
        """Aggregate counts for ``items`` from the indexes; an id with none is absent.

        The counts are advisory: when the index cannot answer, every count and ``as_of`` stay
        ``None`` and the request still succeeds.
        """
        if not items:
            return {}
        try:
            return self._counts.counts(self._tenant_id, [i.collection.collection_id for i in items])
        except Exception:
            logger.warning("collection counts unavailable", exc_info=True)
            return {}
