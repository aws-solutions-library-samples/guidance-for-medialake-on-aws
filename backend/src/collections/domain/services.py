"""Collections domain services — orchestration and business rules.

Holds the behaviour that is neither pure validation nor raw persistence:
hierarchy maintenance, sharing (the ``CollectionMember`` model), asset
membership with exclusion-aware rule reconciliation, favorites, and types.

Design rules honoured here:

* **Ownership** is a user XOR a team; **delete/transfer** is never granted by a
  share (enforced in ``domain.validation``).
* **Sharing** is persisted in the core row's ``shared_with_users`` /
  ``shared_with_teams`` maps — the authz source of truth for the authorizer.
* **Counts** in DynamoDB are an optimistic cache; OpenSearch is the display
  authority, so count adjustment failures never fail a request.
* **Hierarchy moves** only repoint the moved node synchronously; the subtree's
  ``ancestor_ids`` are re-indexed asynchronously off ``CollectionMoved``.
* **Rule reconciliation is bidirectional** and honours exclusion tombstones plus
  manually-added assets (never removed by a rule).
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain import rule_matching, validation
from domain.errors import (
    CollectionTypeInUseError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    NameConflictError,
    RuleEvaluationInProgressError,
    RuleNotFoundError,
)
from domain.events import (
    CollectionCreated,
    CollectionDeleted,
    CollectionFavorited,
    CollectionItemAdded,
    CollectionItemsRemoved,
    CollectionMoved,
    CollectionOwnershipTransferred,
    CollectionRecovered,
    CollectionShared,
    CollectionTypeCreated,
    CollectionTypeDeleted,
    CollectionTypeUpdated,
    CollectionUnfavorited,
    CollectionUpdated,
    DynamicRuleEvaluated,
    ShareRevoked,
)
from domain.models import (
    DEFAULT_COLLECTION_TYPE_ID,
    POSITION_STEP,
    AddedVia,
    Collection,
    CollectionFavorite,
    CollectionItem,
    CollectionMember,
    CollectionRule,
    CollectionType,
    CreationContext,
    CreationSource,
    MembershipType,
    PrincipalType,
    RuleCondition,
    RuleExclusion,
    ShareGrant,
    SharePermission,
    get_current_timestamp,
    permission_at_least,
)

from shared_utilities.refs import RefError, parse_subject_input, ref_key

logger = Logger(child=True)

#: Fields a caller may never set directly on update (server-owned or immutable).
_IMMUTABLE_UPDATE_FIELDS = frozenset(
    {
        "collection_id",
        "tenant_id",
        "owner_id",
        "owner_team_id",
        "collection_type_id",  # type is fixed at creation
        "creation_context",  # immutable provenance
        "shared_with_users",  # via member endpoints only
        "shared_with_teams",
        "asset_count",
        "sub_collection_count",
        "ancestor_ids",
        "parent_collection_id",  # via the move endpoint only
        "status",
        "version",
        "created_at",
        "created_by",
    }
)


class EventPublisher(Protocol):
    """Publishes a domain event object to the bus."""

    def publish(self, event: Any) -> None: ...


class RealtimePublisher(Protocol):
    """Pushes a live update to subscribed WebSocket connections."""

    def publish_realtime(
        self,
        *,
        tenant_id: str,
        channels: list[str],
        message_type: str,
        payload: dict[str, Any],
        coalesce_key: str | None = None,
    ) -> None: ...


#: Realtime channel for one collection's live updates. Tenant-scoped by the
#: transport; the collection scope needs a per-domain subscribe authorizer, so
#: the tenant channel is used for fan-out that every tenant member may see.
def collection_channel(collection_id: str) -> str:
    """Channel for updates about a single collection."""
    return f"collections:collection:{collection_id}"


def tenant_channel(tenant_id: str) -> str:
    """Tenant-wide collections channel (generically authorized same-tenant)."""
    return f"collections:tenant:{tenant_id}"


class Caller:
    """The authenticated caller's authorization context.

    ``team_roles`` maps team id → role (``owner``/``admin``/``member``/
    ``viewer``) and is used both for team-owned collections and team shares.
    """

    def __init__(
        self,
        user_id: str,
        *,
        is_tenant_admin: bool = False,
        team_roles: dict[str, str] | None = None,
    ) -> None:
        self.user_id = user_id
        self.is_tenant_admin = is_tenant_admin
        self.team_roles = team_roles or {}

    @property
    def team_ids(self) -> frozenset[str]:
        return frozenset(self.team_roles)


class CollectionsService:
    """Business logic for collections."""

    def __init__(
        self,
        repository: Any,
        publisher: EventPublisher | None = None,
        realtime: RealtimePublisher | None = None,
        searcher: Any | None = None,
    ) -> None:
        self._repo = repository
        self._publisher = publisher
        self._realtime = realtime
        # A ``(body, cursor) -> (documents, next_cursor)`` callable over the collections
        # index, or None when no search backend is configured. Injected rather than
        # constructed so the query layer stays testable without an account.
        self._searcher = searcher

    # -- helpers -----------------------------------------------------------

    def _emit(self, event: Any) -> None:
        """Publish an event; never let a bus failure fail the write."""
        if self._publisher is None:
            return
        try:
            self._publisher.publish(event)
        except Exception:  # noqa: BLE001 - best-effort emission
            logger.exception(
                "Event publish failed", extra={"detail_type": getattr(event, "detail_type", "?")}
            )

    def _emit_realtime(
        self,
        *,
        tenant_id: str,
        collection_id: str,
        message_type: str,
        payload: dict[str, Any],
        coalesce_key: str | None = None,
    ) -> None:
        """Push a live update onto the shared realtime bus.

        Uses the platform's generalized transport (``RealtimePublishRequested``),
        so no per-domain Lambda or rule is needed in the notifications service.
        Best-effort: a realtime failure must never fail the write that caused it.
        """
        if self._realtime is None:
            return
        try:
            self._realtime.publish_realtime(
                tenant_id=tenant_id,
                channels=[collection_channel(collection_id), tenant_channel(tenant_id)],
                message_type=message_type,
                payload={"collectionId": collection_id, **payload},
                coalesce_key=coalesce_key or collection_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Realtime publish failed", extra={"message_type": message_type})

    def _authorize(self, collection: Collection, caller: Caller, capability: str) -> None:
        """Record-level capability gate (Cedar is the outer, route-level gate)."""
        checks = {
            "read": validation.can_read,
            "write_contents": validation.can_write_contents,
            "edit": validation.can_edit,
            "share": validation.can_share,
            "delete": validation.can_delete,
            "transfer": validation.can_transfer_ownership,
        }
        check = checks[capability]
        validation.require(
            check(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ),
            f"Not permitted to {capability.replace('_', ' ')} this collection",
        )

    def get_collection(self, collection_id: str, caller: Caller) -> Collection:
        """Read a collection after a capability check."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "read")
        return collection

    # -- presentation ------------------------------------------------------

    def present(
        self,
        collection: Collection,
        caller: Caller,
        *,
        favorite_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        """Build the API representation of a collection for one caller.

        Deliberately **does not** include the raw ``shared_with_users`` /
        ``shared_with_teams`` maps. Those are the access-control list: any reader
        could otherwise enumerate every principal with access to a collection
        they merely have viewer rights on. The member list is served by
        ``GET /collections/{id}/members``, which is gated on
        ``collections.members:list``.

        Adds the caller-relative fields the UI needs — ``is_shared``,
        ``is_favorite``, ``my_permission``, and a ``permissions`` block — so the
        client does not have to re-derive authorization rules that live here.

        ``favorite_ids`` lets a list caller resolve favorites once for the whole
        page instead of one lookup per collection.
        """
        data = collection.to_api_response()
        data.pop("shared_with_users", None)
        data.pop("shared_with_teams", None)

        share_count = len(collection.shared_with_users) + len(collection.shared_with_teams)
        data["share_count"] = share_count
        data["is_shared"] = share_count > 0
        data["is_favorite"] = (
            collection.collection_id in favorite_ids
            if favorite_ids is not None
            else self._repo.is_favorite(caller.user_id, collection.collection_id)
        )
        data["my_permission"] = self._effective_permission(collection, caller)
        data["permissions"] = {
            "can_edit": validation.can_edit(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ),
            "can_delete": validation.can_delete(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ),
            "can_share": validation.can_share(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ),
        }
        return data

    def present_many(self, collections: list[Collection], caller: Caller) -> list[dict[str, Any]]:
        """Present a page of collections (favorites resolved in one pass)."""
        if not collections:
            return []
        favorite_ids = {f.collection_id for f in self._repo.list_favorites(caller.user_id)}
        return [self.present(c, caller, favorite_ids=favorite_ids) for c in collections]

    @staticmethod
    def _effective_permission(collection: Collection, caller: Caller) -> str:
        """The caller's effective permission label, for UI affordances."""
        if caller.is_tenant_admin:
            return "admin"
        if collection.owner_id and collection.owner_id == caller.user_id:
            return "owner"
        if collection.owner_team_id:
            role = (caller.team_roles.get(collection.owner_team_id) or "").lower()
            if role in {"owner", "admin"}:
                return "admin"
            if role == "member":
                return "editor"
            if role == "viewer":
                return "viewer"
        grant = collection.shared_with_users.get(caller.user_id)
        best = grant.permission if grant else None
        for team_id in caller.team_roles:
            team_grant = collection.shared_with_teams.get(team_id)
            if team_grant is None:
                continue
            if best is None or permission_at_least(team_grant.permission, best):
                best = team_grant.permission
        return best or "none"

    # -- listing -----------------------------------------------------------

    def list_collections(
        self,
        caller: Caller,
        *,
        limit: int = 50,
        cursor: str | None = None,
        is_shared: bool | None = None,
        search: str | None = None,
        owner_id: str | None = None,
        team_id: str | None = None,
        collection_type_id: str | None = None,
        parent_collection_id: str | None = None,
        root_only: bool = False,
        creation_source: str | None = None,
        pipeline_id: str | None = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
    ) -> tuple[list[Collection], str | None]:
        """List the collections the caller may read, with filters applied.

        Filtering happens **server-side**: a client that asks for
        ``isShared=true`` and silently receives everything is worse than an
        error, because the two dashboard widgets would render identical lists.

        Pagination pages the underlying store until the requested ``limit`` is
        filled, so the cursor stays meaningful when filters are narrow.
        """
        if self._searcher is not None:
            listed = self._list_via_index(
                caller,
                limit=limit,
                cursor=cursor,
                is_shared=is_shared,
                search=search,
                owner_id=owner_id,
                team_id=team_id,
                collection_type_id=collection_type_id,
                parent_collection_id=parent_collection_id,
                root_only=root_only,
                creation_source=creation_source,
                pipeline_id=pipeline_id,
                sort_by=sort_by,
                sort_order=sort_order,
            )
            if listed is not None:
                return listed

        # DEGRADED PATH. Reached only when the index is unavailable or errored — never
        # for a merely lagging index, which returns a successful, slightly stale answer.
        # Sort and pagination semantics differ here (both are bounded by the page walk),
        # which is why the fallback is logged and metered rather than silent.
        matched: list[Collection] = []
        page_cursor = cursor
        # The cursor pointing at the START of the page we are currently reading.
        # If a page overflows the caller's limit, this is what must be returned:
        # advancing to the page's *end* cursor would skip the matches we trimmed.
        page_start_cursor = cursor
        next_cursor: str | None = None
        # Bound the work: with a very narrow filter we stop after a few pages
        # rather than walking the whole tenant.
        for _ in range(10):
            page_start_cursor = page_cursor
            page, page_cursor = self._repo.list_collections(
                limit=max(limit * 2, 50), cursor=page_cursor
            )
            for collection in page:
                if not validation.can_read(
                    collection,
                    caller.user_id,
                    is_tenant_admin=caller.is_tenant_admin,
                    team_roles=caller.team_roles,
                ):
                    continue
                if not self._matches_filters(
                    collection,
                    caller,
                    is_shared=is_shared,
                    search=search,
                    owner_id=owner_id,
                    team_id=team_id,
                    collection_type_id=collection_type_id,
                    parent_collection_id=parent_collection_id,
                    root_only=root_only,
                    creation_source=creation_source,
                    pipeline_id=pipeline_id,
                ):
                    continue
                matched.append(collection)
            next_cursor = page_cursor
            if page_cursor is None or len(matched) >= limit:
                break

        matched = self._sort(matched, sort_by, sort_order)
        if len(matched) > limit:
            # More matches were collected than the caller asked for. Return the
            # cursor for the START of the page where the overflow happened, so the
            # next request re-reads that page and picks up the trimmed matches
            # instead of skipping them.
            matched = matched[:limit]
            next_cursor = page_start_cursor
        return matched, next_cursor

    def _list_via_index(
        self,
        caller: Caller,
        *,
        limit: int,
        cursor: str | None,
        sort_by: str,
        sort_order: str,
        **filters: Any,
    ) -> tuple[list[Collection], str | None] | None:
        """List from the collections index, or ``None`` to fall back.

        Returns the collections in index order. The documents are NOT used as the
        response payload: each id is re-read from DynamoDB, which is the system of record
        and the only place the capability projection is computed. The index decides WHICH
        collections come back; the record decides what the caller may do with each.

        That re-read is a deliberate cost. Serving the projection from the index would
        put a second implementation of capability logic behind a stale copy of the data,
        and capability projection is already a known defect surface.
        """
        from domain import collection_search

        try:
            body = collection_search.build_body(
                tenant_id=self._repo.tenant_id,
                user_id=caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_ids=caller.team_ids,
                limit=limit,
                sort_by=sort_by,
                sort_order=sort_order,
                **filters,
            )
        except collection_search.UnsupportedSortField:
            # A bad sort field is the CALLER's error, not a backend failure. Falling back
            # would silently reorder their results, which is the behaviour this replaces.
            raise

        try:
            documents, next_cursor = self._searcher(body, cursor)
        except Exception:  # noqa: BLE001 - any backend failure degrades, none fails the read
            logger.exception(
                "Collections index query failed; falling back to the store scan",
                extra={"tenant_id": self._repo.tenant_id, "sort_by": sort_by},
            )
            # Deliberately a log field rather than a Powertools metric: this module is
            # domain code and carries no AWS imports. The handler's metrics middleware
            # picks the field up, and the alarm keys on it.
            logger.warning(
                "CollectionsListDegraded",
                extra={"degraded": True, "reason": "collections_index_unavailable"},
            )
            return None

        collections: list[Collection] = []
        for document in documents:
            collection_id = document.get("collection_id")
            if not collection_id:
                continue
            record = self._repo.get_collection(collection_id)
            if record is None:
                # Indexed but no longer in the store: the delete has not propagated yet.
                # Dropping it is correct — the store is authoritative — and it is why the
                # caller may see a short page rather than exactly ``limit`` rows.
                continue
            collections.append(record)
        return collections, next_cursor

    def _matches_filters(
        self,
        collection: Collection,
        caller: Caller,
        *,
        is_shared: bool | None,
        search: str | None,
        owner_id: str | None,
        team_id: str | None,
        collection_type_id: str | None,
        parent_collection_id: str | None,
        root_only: bool,
        creation_source: str | None,
        pipeline_id: str | None,
    ) -> bool:
        """Predicate for the list filters."""
        if is_shared is not None:
            # "Shared with me" means the caller's access comes from a share,
            # not from owning it — that is what distinguishes the two dashboard
            # widgets.
            owned_by_caller = collection.owner_id == caller.user_id
            owned_by_my_team = bool(
                collection.owner_team_id and collection.owner_team_id in caller.team_roles
            )
            shared_to_caller = not owned_by_caller and not owned_by_my_team
            if is_shared is not shared_to_caller:
                return False
        if search:
            needle = search.strip().casefold()
            haystack = f"{collection.name} {collection.description}".casefold()
            if needle not in haystack:
                return False
        if owner_id and collection.owner_id != owner_id:
            return False
        if team_id and collection.owner_team_id != team_id:
            return False
        if collection_type_id and collection.collection_type_id != collection_type_id:
            return False
        if root_only and collection.parent_collection_id:
            return False
        if parent_collection_id and collection.parent_collection_id != parent_collection_id:
            return False
        context = collection.creation_context
        if creation_source and (context is None or context.source != creation_source):
            return False
        return not (pipeline_id and (context is None or context.pipeline_id != pipeline_id))

    @staticmethod
    def _sort(collections: list[Collection], sort_by: str, sort_order: str) -> list[Collection]:
        """Sort a page by one of the supported fields.

        Accepts the camelCase spelling as well as the internal one. The wire
        convention in this repo is camelCase, and the route passes ``sortBy``
        straight through, so a caller sending ``updatedAt`` previously fell into
        the ``keys.get(...)`` default and got the default sort instead — the
        request succeeded and quietly ignored what was asked for.
        """
        keys = {
            "name": lambda c: c.name.casefold(),
            "created_at": lambda c: c.created_at,
            "updated_at": lambda c: c.updated_at,
            "asset_count": lambda c: c.asset_count,
        }
        aliases = {
            "createdAt": "created_at",
            "updatedAt": "updated_at",
            "assetCount": "asset_count",
        }
        key = keys.get(aliases.get(sort_by, sort_by), keys["updated_at"])
        return sorted(collections, key=key, reverse=sort_order != "asc")

    # -- CRUD --------------------------------------------------------------

    def create_collection(
        self,
        *,
        name: str,
        caller: Caller,
        tenant_id: str,
        description: str | None = None,
        collection_type_id: str = DEFAULT_COLLECTION_TYPE_ID,
        parent_collection_id: str | None = None,
        membership_type: str = MembershipType.MANUAL.value,
        owner_team_id: str | None = None,
        color: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        creation_context: dict[str, Any] | None = None,
    ) -> Collection:
        """Create a collection.

        Ownership defaults to the caller (user-owned); passing ``owner_team_id``
        makes it team-owned, which requires the caller to be a member of that
        team with at least ``member``.
        """
        clean_name = validation.validate_name(name)
        clean_description = validation.validate_description(description)

        if membership_type not in {m.value for m in MembershipType}:
            raise CollectionValidationError(
                "membershipType must be manual, dynamic, or hybrid",
                field="membershipType",
            )

        # Ownership: user XOR team.
        owner_id: str | None = None
        if owner_team_id:
            role = (caller.team_roles.get(owner_team_id) or "").lower()
            if not caller.is_tenant_admin and role not in {"owner", "admin", "member"}:
                from domain.errors import NotTeamMemberError

                raise NotTeamMemberError("You must be a member of the team to assign it as owner")
        else:
            owner_id = caller.user_id
        validation.validate_ownership(owner_id, owner_team_id)

        # The type must exist. The `default` type is a SYSTEM type that every
        # tenant is entitled to, so seed it on demand rather than requiring a
        # deploy-time hook: tenants are created dynamically, so nothing at deploy
        # time can seed a tenant that does not exist yet.
        #
        # This was a real gap, not a theoretical one. `seed_default_type` existed
        # but nothing in the service or the infrastructure ever called it — only
        # test fixtures did — so on a freshly deployed environment EVERY
        # create_collection failed with COLLECTION_TYPE_NOT_FOUND and the service
        # was unusable. The unit tests could not catch it because they seeded the
        # type themselves.
        if self._repo.get_collection_type(collection_type_id) is None:
            if collection_type_id == DEFAULT_COLLECTION_TYPE_ID:
                # Idempotent (conditional put); a concurrent first-write races
                # harmlessly and both callers proceed.
                self.seed_default_type(tenant_id)
            if self._repo.get_collection_type(collection_type_id) is None:
                raise CollectionTypeNotFoundError(
                    f"Collection type '{collection_type_id}' does not exist"
                )

        # Hierarchy placement.
        ancestor_ids: list[str] = []
        if parent_collection_id:
            parent = self._repo.get_collection(parent_collection_id)
            self._authorize(parent, caller, "write_contents")
            validation.validate_depth(parent.ancestor_ids)
            ancestor_ids = [*parent.ancestor_ids, parent.collection_id]

        if self._repo.name_exists_in_parent(clean_name, parent_collection_id):
            raise NameConflictError(f"A collection named '{clean_name}' already exists here")

        now = get_current_timestamp()
        context = self._build_creation_context(creation_context, caller)

        collection = Collection(
            tenant_id=tenant_id,
            collection_id=str(uuid.uuid4()),
            name=clean_name,
            description=clean_description,
            collection_type_id=collection_type_id,
            owner_id=owner_id,
            owner_team_id=owner_team_id,
            parent_collection_id=parent_collection_id,
            ancestor_ids=ancestor_ids,
            color=color,
            membership_type=membership_type,
            metadata=metadata or {},
            tags=tags or [],
            creation_context=context,
            created_at=now,
            created_by=caller.user_id,
            updated_at=now,
            updated_by=caller.user_id,
        )
        created = self._repo.create_collection(collection)

        if parent_collection_id:
            self._repo.adjust_counts(parent_collection_id, sub_collection_delta=1)

        self._emit(
            CollectionCreated(
                collection_id=created.collection_id,
                tenant_id=tenant_id,
                name=created.name,
                collection_type_id=created.collection_type_id,
                owner_id=created.owner_id,
                owner_team_id=created.owner_team_id,
                parent_collection_id=created.parent_collection_id,
                membership_type=created.membership_type,
                creation_source=context.source if context else CreationSource.MANUAL.value,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return created

    @staticmethod
    def _build_creation_context(raw: dict[str, Any] | None, caller: Caller) -> CreationContext:
        """Normalise + validate the immutable provenance block."""
        if not raw:
            return CreationContext(source=CreationSource.MANUAL.value, created_by=caller.user_id)
        source = raw.get("source", CreationSource.MANUAL.value)
        if source not in {s.value for s in CreationSource}:
            raise CollectionValidationError(
                "creationContext.source must be manual, pipeline, agent, or template",
                field="creationContext.source",
            )
        if source == CreationSource.PIPELINE.value:
            missing = [
                key for key in ("pipeline_id", "execution_id", "node_id") if not raw.get(key)
            ]
            if missing:
                raise CollectionValidationError(
                    f"creationContext for a pipeline requires {sorted(missing)}",
                    field="creationContext",
                )
        return CreationContext(
            source=source,
            created_by=raw.get("created_by") or caller.user_id,
            pipeline_id=raw.get("pipeline_id"),
            pipeline_name=raw.get("pipeline_name"),
            execution_id=raw.get("execution_id"),
            node_id=raw.get("node_id"),
            node_name=raw.get("node_name"),
        )

    def update_collection(
        self, collection_id: str, updates: dict[str, Any], caller: Caller
    ) -> Collection:
        """Update mutable collection fields (name/description/metadata/colour).

        Cover art is deliberately not settable here: it is image bytes with an
        ingest policy and a supersede obligation, which a generic field patch
        cannot express. See :meth:`set_cover_art`.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        rejected = sorted(set(updates) & _IMMUTABLE_UPDATE_FIELDS)
        if rejected:
            raise CollectionValidationError(f"These fields cannot be updated here: {rejected}")

        applied: dict[str, Any] = {}
        changes: dict[str, dict[str, Any]] = {}

        if "name" in updates:
            new_name = validation.validate_name(updates["name"])
            if new_name != collection.name:
                if self._repo.name_exists_in_parent(
                    new_name, collection.parent_collection_id, exclude_id=collection_id
                ):
                    raise NameConflictError(f"A collection named '{new_name}' already exists here")
                applied["name"] = new_name
                changes["name"] = {"old": collection.name, "new": new_name}

        if "description" in updates:
            new_desc = validation.validate_description(updates["description"])
            applied["description"] = new_desc
            changes["description"] = {"old": collection.description, "new": new_desc}

        for field_name in (
            "metadata",
            "tags",
            "color",
            "membership_type",
            "schema_id",
        ):
            if field_name in updates:
                value = updates[field_name]
                if field_name == "membership_type" and value not in {
                    m.value for m in MembershipType
                }:
                    raise CollectionValidationError(
                        "membershipType must be manual, dynamic, or hybrid",
                        field="membershipType",
                    )
                applied[field_name] = value
                changes[field_name] = {
                    "old": getattr(collection, field_name, None),
                    "new": value,
                }

        if not applied:
            return collection

        now = get_current_timestamp()
        applied["updated_at"] = now
        applied["updated_by"] = caller.user_id
        updated = self._repo.update_collection(collection_id, applied)

        self._emit(
            CollectionUpdated(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                changes=changes,
                version=updated.version,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return updated

    def set_cover_art(
        self,
        collection_id: str,
        caller: Caller,
        *,
        slot: str,
        record: dict[str, Any],
    ) -> tuple[Collection, str | None]:
        """Store a cover-art record on a slot, returning the replaced object key.

        The caller (the route) has already validated and stored the bytes; this is
        the bookkeeping half. The returned key is the object the write replaced, so
        the route can start its retention clock — returned rather than acted on
        here because this layer owns no S3 client.

        Authorized as ``edit``: choosing a cover changes how the collection
        presents, which is an edit, not a share or a delete.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        cover_art = dict(collection.cover_art or {})
        previous = cover_art.get(slot) or {}
        replaced_key = str(previous.get("objectKey") or "") or None
        cover_art[slot] = record

        now = get_current_timestamp()
        updated = self._repo.update_collection(
            collection_id,
            {"cover_art": cover_art, "updated_at": now, "updated_by": caller.user_id},
        )
        self._emit(
            CollectionUpdated(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                # The path, not the record: the event is what the search
                # projection and the live card read, and neither needs the
                # licence block.
                changes={
                    "cover_art": {
                        "old": (previous or {}).get("mediaPath"),
                        "new": record.get("mediaPath"),
                    }
                },
                version=updated.version,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return updated, replaced_key

    def clear_cover_art(
        self, collection_id: str, caller: Caller, *, slot: str
    ) -> tuple[Collection, str | None]:
        """Remove a slot's cover art, returning the object key that was dropped."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        cover_art = dict(collection.cover_art or {})
        previous = cover_art.pop(slot, None) or {}
        dropped_key = str(previous.get("objectKey") or "") or None
        if not previous:
            # Nothing stored for this slot. Returning the collection unchanged
            # keeps DELETE idempotent rather than writing an identical row and
            # emitting an event that says nothing changed.
            return collection, None

        now = get_current_timestamp()
        updated = self._repo.update_collection(
            collection_id,
            {"cover_art": cover_art, "updated_at": now, "updated_by": caller.user_id},
        )
        self._emit(
            CollectionUpdated(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                changes={"cover_art": {"old": previous.get("mediaPath"), "new": None}},
                version=updated.version,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return updated, dropped_key

    def list_cover_art_credits(
        self,
        caller: Caller,
        *,
        limit: int = 100,
        cursor: str | None = None,
        attributed_only: bool = True,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Cover art the caller may see, one entry per (collection, slot).

        Flattened by SLOT rather than by collection: the credit belongs to an
        image, and a collection with both a poster and a banner from different
        sources owes two distinct credits.

        Filtered by ``can_read``, so the list cannot become a way to enumerate
        collections the caller has no access to. That is the same rule the ordinary
        listing applies — attribution is an obligation to display art the viewer
        can already reach, not a licence to widen who can see that it exists.

        ``attributed_only`` defaults to true (the set with a credit to honour);
        false is the provenance audit view, which wants art whose licence requires
        nothing as well.
        """
        collections, next_cursor = self._repo.list_with_cover_art(limit=limit, cursor=cursor)
        credits: list[dict[str, Any]] = []
        for collection in collections:
            if not validation.can_read(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ):
                continue
            for slot, record in (collection.cover_art or {}).items():
                if not isinstance(record, dict):
                    continue
                if attributed_only and not record.get("attribution"):
                    continue
                credits.append(
                    {
                        **record,
                        "slot": slot,
                        "collectionId": collection.collection_id,
                        "collectionName": collection.name,
                    }
                )
        return credits, next_cursor

    def delete_collection(
        self, collection_id: str, caller: Caller, *, cascade: bool = False
    ) -> Collection:
        """Soft-delete a collection (recoverable for 30 days).

        Assets are never deleted — only membership rows go away at purge time.
        Children must be handled explicitly: ``cascade`` soft-deletes the whole
        subtree, otherwise a collection with children is rejected.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "delete")

        children = self._repo.list_children(collection_id)
        if children and not cascade:
            raise CollectionValidationError(
                "Collection has sub-collections — pass cascade=true to delete them too",
                error_code="HAS_CHILDREN",
            )

        if cascade:
            for child in children:
                # Depth-first so counts unwind cleanly.
                self.delete_collection(child.collection_id, caller, cascade=True)

        deleted = self._repo.soft_delete_collection(collection_id, caller.user_id)

        if collection.parent_collection_id:
            self._repo.adjust_counts(collection.parent_collection_id, sub_collection_delta=-1)

        self._emit(
            CollectionDeleted(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                name=collection.name,
                collection_type_id=collection.collection_type_id,
                owner_id=collection.owner_id,
                owner_team_id=collection.owner_team_id,
                asset_count=collection.asset_count,
                deletion_type="soft",
                recoverable_until=deleted.scheduled_purge_at,
                performed_by=caller.user_id,
                performed_at=deleted.updated_at,
            )
        )
        return deleted

    def recover_collection(self, collection_id: str, caller: Caller) -> Collection:
        """Restore a soft-deleted collection within its retention window."""
        collection = self._repo.get_collection(collection_id, include_deleted=True)
        self._authorize(collection, caller, "delete")  # same narrow authority
        recovered = self._repo.recover_collection(collection_id, caller.user_id)
        if recovered.parent_collection_id:
            self._repo.adjust_counts(recovered.parent_collection_id, sub_collection_delta=1)
        self._emit(
            CollectionRecovered(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                performed_by=caller.user_id,
                performed_at=recovered.updated_at,
            )
        )
        return recovered

    # -- hierarchy ---------------------------------------------------------

    def move_collection(
        self, collection_id: str, new_parent_id: str | None, caller: Caller
    ) -> Collection:
        """Re-parent a collection.

        Synchronously repoints only this node (and validates depth/cycles); the
        subtree's denormalized ``ancestor_ids`` are re-indexed asynchronously by
        the worker consuming ``CollectionMoved``.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        old_parent_id = collection.parent_collection_id
        if new_parent_id == old_parent_id:
            return collection

        new_ancestors: list[str] = []
        if new_parent_id:
            parent = self._repo.get_collection(new_parent_id)
            self._authorize(parent, caller, "write_contents")
            validation.validate_no_cycle(collection_id, parent.ancestor_ids, new_parent_id)
            validation.validate_depth(parent.ancestor_ids)
            new_ancestors = [*parent.ancestor_ids, parent.collection_id]

        if self._repo.name_exists_in_parent(
            collection.name, new_parent_id, exclude_id=collection_id
        ):
            raise NameConflictError(
                f"A collection named '{collection.name}' already exists in the target"
            )

        now = get_current_timestamp()
        updated = self._repo.update_collection(
            collection_id,
            {
                "parent_collection_id": new_parent_id,
                "ancestor_ids": new_ancestors,
                "updated_at": now,
                "updated_by": caller.user_id,
            },
        )

        if old_parent_id:
            self._repo.adjust_counts(old_parent_id, sub_collection_delta=-1)
        if new_parent_id:
            self._repo.adjust_counts(new_parent_id, sub_collection_delta=1)

        self._emit(
            CollectionMoved(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                old_parent_collection_id=old_parent_id,
                new_parent_collection_id=new_parent_id,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return updated

    def get_ancestors(self, collection_id: str, caller: Caller) -> list[Collection]:
        """Root→parent chain for breadcrumbs."""
        collection = self.get_collection(collection_id, caller)
        ancestors: list[Collection] = []
        for ancestor_id in collection.ancestor_ids:
            found = self._repo.find_collection(ancestor_id)
            if found is not None:
                ancestors.append(found)
        return ancestors

    def list_children(
        self,
        collection_id: str,
        caller: Caller,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[Collection], str | None]:
        """Direct children the caller may see, paged.

        Bounded so a collection with many children cannot return an unbounded
        payload. The cursor is an offset into the readability-filtered child
        list. The store lookup queries the parent → children GSI
        (``list_children``).
        """
        self.get_collection(collection_id, caller)  # authorize the parent
        children = [
            child
            for child in self._repo.list_children(collection_id)
            if validation.can_read(
                child,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            )
        ]
        children.sort(key=lambda c: c.name.casefold())
        try:
            start = int(cursor) if cursor else 0
        except ValueError:
            start = 0
        page = children[start : start + limit]
        next_cursor = str(start + limit) if start + limit < len(children) else None
        return page, next_cursor

    # -- item membership --------------------------------

    @staticmethod
    def _parse_item_input(raw: dict[str, Any]) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
        """``{ref, provenance?}`` → ``(ref, ref_key, provenance)``; refuses entities.

        Validated by the shared parser so a location-shaped ref or a namespace
        smuggled as identity is refused with the parser's own message.
        """
        try:
            parsed = parse_subject_input(
                {"ref": raw.get("ref"), "provenance": list(raw.get("provenance") or [])}
            )
        except RefError as exc:
            raise CollectionValidationError(f"Invalid item: {exc}") from None
        if parsed.ref.kind == "entity":
            raise CollectionValidationError("A collection holds assets and asset segments only")
        return (
            parsed.ref.model_dump(mode="json", by_alias=True),
            ref_key(parsed.ref),
            [p.model_dump(mode="json", by_alias=True) for p in parsed.provenance],
        )

    def add_items(
        self,
        collection_id: str,
        items: list[dict[str, Any]],
        caller: Caller,
        *,
        added_via: str = AddedVia.MANUAL.value,
        rule_id: str | None = None,
    ) -> dict[str, Any]:
        """Add items (``[{ref, provenance?}]``) to a collection. Idempotent per key.

        Returns an ``{added, skipped, failed}`` summary so batch callers can report
        partial success. Positions are appended at ``max + POSITION_STEP`` in request
        order, so a batch add lands in the order it was sent.
        """
        validation.validate_batch_size(items)
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "write_contents")

        parsed = [self._parse_item_input(raw) for raw in items]

        now = get_current_timestamp()
        added: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        position = self._repo.max_position(collection_id)

        for ref, key, provenance in parsed:
            position += POSITION_STEP
            item = CollectionItem(
                tenant_id=collection.tenant_id,
                collection_id=collection_id,
                ref=ref,
                ref_key=key,
                provenance=provenance,
                added_at=now,
                added_by=caller.user_id,
                added_via=added_via,
                rule_id=rule_id,
                position=position,
            )
            try:
                inserted = self._repo.add_item(item)
            except Exception:  # noqa: BLE001 - report, don't abort the batch
                logger.exception("Failed to add item", extra={"ref_key": key})
                failed.append({"ref_key": key, "error": "Write failed"})
                position -= POSITION_STEP
                continue
            if inserted:
                added.append({"ref": ref, "ref_key": key, "added_at": now, "position": position})
            else:
                # Adds are idempotent, so an item already present is NOT a failure —
                # reporting it as one made a re-add look like an error.
                skipped.append({"ref_key": key, "reason": "Item already in collection"})
                position -= POSITION_STEP

        if added:
            self._repo.adjust_counts(collection_id, asset_delta=len(added))
            new_count = collection.asset_count + len(added)
            for entry in added:
                self._emit(
                    CollectionItemAdded(
                        collection_id=collection_id,
                        tenant_id=collection.tenant_id,
                        ref=entry["ref"],
                        ref_key=entry["ref_key"],
                        asset_id=str(entry["ref"].get("assetId") or ""),
                        added_by=caller.user_id,
                        added_via=added_via,
                        new_item_count=new_count,
                    )
                )
            # One coalesced realtime message per batch, not per item — a
            # 100-item add should refresh the open view once.
            self._emit_realtime(
                tenant_id=collection.tenant_id,
                collection_id=collection_id,
                message_type="collections.membership_changed",
                payload={"added": len(added), "removed": 0, "itemCount": new_count},
            )

        return {
            "added": {"count": len(added), "items": added},
            "skipped": {"count": len(skipped), "items": skipped},
            "failed": {"count": len(failed), "items": failed},
        }

    def remove_items(
        self,
        collection_id: str,
        ref_keys: list[str],
        caller: Caller,
        *,
        removed_via: str = AddedVia.MANUAL.value,
    ) -> dict[str, Any]:
        """Remove items by key from a collection.

        When a **rule-added** item is removed manually, an exclusion tombstone
        is written so the evaluator never re-adds it — this is what makes hybrid
        collections behave the way users expect.
        """
        validation.validate_batch_size(ref_keys)
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "write_contents")

        now = get_current_timestamp()
        removed: list[str] = []
        removed_assets: list[str] = []
        not_found: list[str] = []
        excluded: list[str] = []
        failed_exclusions: list[str] = []
        manual_removal = removed_via == AddedVia.MANUAL.value

        # Resolve membership up front so the exclusion cap is checked BEFORE
        # anything is deleted. Checking it mid-loop meant a batch that overflowed
        # the cap raised with items already removed from the table but the count
        # never adjusted and no removal events emitted — the collection's
        # count drifted and the projection never learned.
        members = {key: self._repo.get_item(collection_id, key) for key in ref_keys}
        rule_added = [
            key for key, item in members.items() if item and item.added_via == AddedVia.RULE.value
        ]
        if manual_removal and rule_added:
            validation.validate_exclusion_capacity(
                len(self._repo.list_exclusions(collection_id)), len(rule_added)
            )

        for key in ref_keys:
            item = members.get(key)
            was_rule_added = bool(item and item.added_via == AddedVia.RULE.value)

            if not self._repo.remove_item(collection_id, key):
                not_found.append(key)
                continue
            removed.append(key)
            if item and item.asset_id:
                removed_assets.append(item.asset_id)

            if manual_removal and was_rule_added:
                try:
                    self._repo.add_exclusion(
                        RuleExclusion(
                            tenant_id=collection.tenant_id,
                            collection_id=collection_id,
                            ref_key=key,
                            excluded_at=now,
                            excluded_by=caller.user_id,
                        )
                    )
                    excluded.append(key)
                except Exception:  # noqa: BLE001 - reported, never aborts the batch
                    # The item is already removed. A missing tombstone means the
                    # evaluator may re-add it, which is recoverable and now
                    # reported; losing the count adjustment and the removal event
                    # for the whole batch would not be.
                    logger.exception(
                        "Failed to write rule exclusion",
                        extra={"collection_id": collection_id, "ref_key": key},
                    )
                    failed_exclusions.append(key)

        if removed:
            self._repo.adjust_counts(collection_id, asset_delta=-len(removed))
            new_count = max(collection.asset_count - len(removed), 0)
            self._emit(
                CollectionItemsRemoved(
                    collection_id=collection_id,
                    tenant_id=collection.tenant_id,
                    ref_keys=removed,
                    asset_ids=sorted(set(removed_assets)),
                    removed_by=caller.user_id,
                    removed_via=removed_via,
                    new_item_count=new_count,
                )
            )
            self._emit_realtime(
                tenant_id=collection.tenant_id,
                collection_id=collection_id,
                message_type="collections.membership_changed",
                payload={"added": 0, "removed": len(removed), "itemCount": new_count},
            )

        return {
            "removed": removed,
            "removed_count": len(removed),
            "not_found": not_found,
            "excluded_from_rules": excluded,
            # Items removed whose tombstone could not be written: the removal
            # stands, but a rule may re-add them on the next evaluation.
            "failed_exclusions": failed_exclusions,
        }

    def replace_item(
        self, collection_id: str, ref_key_to_replace: str, raw: dict[str, Any], caller: Caller
    ) -> CollectionItem:
        """Change an item's in/out: the new item takes the old one's position.

        Owner decision: editing a segment's range is a replacement at the
        same position, not a reorder and not a second item. Refuses when the old
        item is absent or the new key is already present.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "write_contents")
        current = self._repo.get_item(collection_id, ref_key_to_replace)
        if current is None:
            raise CollectionValidationError(f"Item {ref_key_to_replace} is not in the collection")
        ref, key, provenance = self._parse_item_input(raw)
        if key == ref_key_to_replace:
            return current
        if str(ref.get("assetId") or "") != current.asset_id:
            raise CollectionValidationError(
                "A replacement must keep the same owning asset; add the new item instead"
            )
        item = CollectionItem(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            ref=ref,
            ref_key=key,
            provenance=provenance,
            added_at=get_current_timestamp(),
            added_by=caller.user_id,
            added_via=AddedVia.MANUAL.value,
            position=current.position,
        )
        if not self._repo.put_item_replacing(item, ref_key_to_replace):
            raise CollectionValidationError(
                f"Could not replace {ref_key_to_replace}: it moved or {key} already exists"
            )
        self._emit(
            CollectionItemsRemoved(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                ref_keys=[ref_key_to_replace],
                asset_ids=[current.asset_id] if current.asset_id else [],
                removed_by=caller.user_id,
                removed_via=AddedVia.MANUAL.value,
                new_item_count=collection.asset_count,
            )
        )
        self._emit(
            CollectionItemAdded(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                ref=ref,
                ref_key=key,
                asset_id=str(ref.get("assetId") or ""),
                added_by=caller.user_id,
                added_via=AddedVia.MANUAL.value,
                new_item_count=collection.asset_count,
            )
        )
        self._emit_realtime(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            message_type="collections.membership_changed",
            payload={"added": 1, "removed": 1, "itemCount": collection.asset_count},
        )
        return item

    def reorder_item(
        self,
        collection_id: str,
        ref_key_to_move: str,
        caller: Caller,
        *,
        after: str | None = None,
        before: str | None = None,
    ) -> list[CollectionItem]:
        """Place an item between its neighbours; renumber when the gap closes.

        ``after``/``before`` name neighbouring item keys (either may be ``None`` for
        the start/end). The new position is the midpoint; when no integer fits
        between the neighbours the whole collection is renumbered at
        ``POSITION_STEP`` intervals first. Returns the collection in play order.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "write_contents")
        items = self._repo.list_all_items(collection_id)
        by_key = {i.ref_key: i for i in items}
        if ref_key_to_move not in by_key:
            raise CollectionValidationError(f"Item {ref_key_to_move} is not in the collection")
        for neighbour in (after, before):
            if neighbour is not None and neighbour not in by_key:
                raise CollectionValidationError(f"Item {neighbour} is not in the collection")
        if after is not None and before is not None:
            # The neighbours must be adjacent in play order once the moving item is lifted out.
            order = [i.ref_key for i in items if i.ref_key != ref_key_to_move]
            if order.index(after) + 1 != order.index(before):
                raise CollectionValidationError("after and before are not adjacent")

        def _midpoint(lo: int | None, hi: int | None) -> int | None:
            """Integer strictly between the neighbours; ``None`` when none exists."""
            if lo is None and hi is None:
                return POSITION_STEP
            if lo is None:
                return hi // 2 if hi is not None and hi > 1 else None
            if hi is None:
                return lo + POSITION_STEP
            return (lo + hi) // 2 if hi - lo > 1 else None

        lo = by_key[after].position if after is not None else None
        hi = by_key[before].position if before is not None else None
        target = _midpoint(lo, hi)
        if target is None or (lo is not None and target <= lo) or (hi is not None and target >= hi):
            # Gap closed: renumber everything but the mover, then compute again.
            # Start at 2×STEP so there is always room before the first item too.
            others = [i for i in items if i.ref_key != ref_key_to_move]
            for index, item in enumerate(others, start=2):
                new_pos = index * POSITION_STEP
                if item.position != new_pos:
                    self._repo.set_position(collection_id, item.ref_key, new_pos)
                    item.position = new_pos
            by_key = {i.ref_key: i for i in others}
            lo = by_key[after].position if after is not None else None
            hi = by_key[before].position if before is not None else None
            target = _midpoint(lo, hi)
            assert target is not None  # noqa: S101 — renumbered gaps are POSITION_STEP wide
        if not self._repo.set_position(collection_id, ref_key_to_move, target):
            raise CollectionValidationError(f"Item {ref_key_to_move} is not in the collection")
        self._emit_realtime(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            message_type="collections.order_changed",
            payload={"refKey": ref_key_to_move, "position": target},
        )
        return self._repo.list_all_items(collection_id)

    def list_items(
        self,
        collection_id: str,
        caller: Caller,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[CollectionItem], str | None]:
        """Page a collection's items (key order; see ``Repository.list_items``)."""
        self.get_collection(collection_id, caller)
        return self._repo.list_items(collection_id, limit=limit, cursor=cursor)

    def list_items_ordered(self, collection_id: str, caller: Caller) -> list[CollectionItem]:
        """Every item in play order ``(position, ref_key)``."""
        self.get_collection(collection_id, caller)
        return self._repo.list_all_items(collection_id)

    def reinclude_item(self, collection_id: str, ref_key_value: str, caller: Caller) -> None:
        """Clear an exclusion tombstone so rules may re-add the item."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "write_contents")
        self._repo.remove_exclusion(collection_id, ref_key_value)

    # -- members (people access / sharing) ---------------------------------

    def add_member(
        self,
        collection_id: str,
        principal_id: str,
        caller: Caller,
        *,
        principal_type: str = PrincipalType.USER.value,
        permission: str = SharePermission.VIEWER.value,
        expires_at: str | None = None,
    ) -> CollectionMember:
        """Share a collection with a user or team at a permission level."""
        validation.validate_principal_type(principal_type)
        validation.validate_permission(permission)

        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "share")

        if principal_type == PrincipalType.USER.value and principal_id == collection.owner_id:
            raise CollectionValidationError("The owner already has full access")
        if principal_type == PrincipalType.TEAM.value and principal_id == collection.owner_team_id:
            raise CollectionValidationError("The owning team already has full access")

        attribute = (
            "shared_with_users"
            if principal_type == PrincipalType.USER.value
            else "shared_with_teams"
        )
        current: dict[str, ShareGrant] = dict(getattr(collection, attribute))
        if principal_id not in current:
            validation.validate_share_capacity(collection)

        now = get_current_timestamp()
        grant = ShareGrant(
            permission=permission,
            shared_by=caller.user_id,
            shared_at=now,
            expires_at=expires_at,
        )
        current[principal_id] = grant

        self._repo.update_collection(
            collection_id,
            {
                attribute: {
                    pid: g.model_dump(mode="json", exclude_none=True) for pid, g in current.items()
                },
                "updated_at": now,
                "updated_by": caller.user_id,
            },
        )

        self._emit(
            CollectionShared(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                principal_type=principal_type,
                principal_id=principal_id,
                permission=permission,
                shared_by=caller.user_id,
                shared_at=now,
                expires_at=expires_at,
            )
        )
        return CollectionMember(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            principal_id=principal_id,
            principal_type=principal_type,
            permission=permission,
            shared_by=caller.user_id,
            shared_at=now,
            expires_at=expires_at,
        )

    def remove_member(self, collection_id: str, principal_id: str, caller: Caller) -> bool:
        """Revoke a user's or team's access. Returns False when absent."""
        collection = self._repo.get_collection(collection_id)
        # A principal may always remove *itself* from a share.
        if principal_id != caller.user_id:
            self._authorize(collection, caller, "share")

        for attribute, principal_type in (
            ("shared_with_users", PrincipalType.USER.value),
            ("shared_with_teams", PrincipalType.TEAM.value),
        ):
            current: dict[str, ShareGrant] = dict(getattr(collection, attribute))
            if principal_id not in current:
                continue
            del current[principal_id]
            now = get_current_timestamp()
            self._repo.update_collection(
                collection_id,
                {
                    attribute: {
                        pid: g.model_dump(mode="json", exclude_none=True)
                        for pid, g in current.items()
                    },
                    "updated_at": now,
                    "updated_by": caller.user_id,
                },
            )
            self._emit(
                ShareRevoked(
                    collection_id=collection_id,
                    tenant_id=collection.tenant_id,
                    principal_type=principal_type,
                    principal_id=principal_id,
                    revoked_by=caller.user_id,
                    revoked_at=now,
                )
            )
            return True
        return False

    def list_members(self, collection_id: str, caller: Caller) -> list[CollectionMember]:
        """The users and teams a collection is shared with."""
        collection = self.get_collection(collection_id, caller)
        members: list[CollectionMember] = []
        for attribute, principal_type in (
            ("shared_with_users", PrincipalType.USER.value),
            ("shared_with_teams", PrincipalType.TEAM.value),
        ):
            for principal_id, grant in getattr(collection, attribute).items():
                members.append(
                    CollectionMember(
                        tenant_id=collection.tenant_id,
                        collection_id=collection_id,
                        principal_id=principal_id,
                        principal_type=principal_type,
                        permission=grant.permission,
                        shared_by=grant.shared_by,
                        shared_at=grant.shared_at,
                        expires_at=grant.expires_at,
                    )
                )
        members.sort(key=lambda m: (m.principal_type, m.principal_id))
        return members

    # -- team ownership ----------------------------------------------------

    def transfer_ownership(
        self, collection_id: str, target_team_id: str, caller: Caller
    ) -> Collection:
        """Move a collection to a different owning team."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "transfer")

        role = (caller.team_roles.get(target_team_id) or "").lower()
        if not caller.is_tenant_admin and role not in {"owner", "admin", "member"}:
            from domain.errors import NotTeamMemberError

            raise NotTeamMemberError("You must be a member of the target team")

        now = get_current_timestamp()
        updated = self._repo.update_collection(
            collection_id,
            {
                "owner_team_id": target_team_id,
                "owner_id": None,
                "updated_at": now,
                "updated_by": caller.user_id,
            },
        )
        self._emit(
            CollectionOwnershipTransferred(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                source_team_id=collection.owner_team_id,
                target_team_id=target_team_id,
                performed_by=caller.user_id,
                performed_at=now,
            )
        )
        return updated

    # -- favorites ---------------------------------------------------------

    def add_favorite(self, collection_id: str, caller: Caller) -> None:
        """Favorite a collection for the calling user."""
        collection = self.get_collection(collection_id, caller)
        self._repo.add_favorite(
            CollectionFavorite(
                tenant_id=collection.tenant_id,
                user_id=caller.user_id,
                collection_id=collection_id,
                favorited_at=get_current_timestamp(),
            )
        )
        self._emit(
            CollectionFavorited(
                collection_id=collection_id,
                tenant_id=collection.tenant_id,
                user_id=caller.user_id,
            )
        )

    def remove_favorite(self, collection_id: str, caller: Caller, tenant_id: str) -> None:
        """Un-favorite a collection for the calling user."""
        self._repo.remove_favorite(caller.user_id, collection_id)
        self._emit(
            CollectionUnfavorited(
                collection_id=collection_id,
                tenant_id=tenant_id,
                user_id=caller.user_id,
            )
        )

    def list_favorites(
        self, caller: Caller, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[Collection], str | None]:
        """The caller's favorite collections they can still read.

        Paged so a heavy favorites list cannot return an unbounded payload. The
        cursor is an offset into the (time-ordered) favorites list; favorites are
        append-mostly, so an offset cursor is stable enough here and avoids
        threading a DynamoDB key through a list that is filtered by readability.
        """
        favorites = self._repo.list_favorites(caller.user_id)
        try:
            start = int(cursor) if cursor else 0
        except ValueError:
            start = 0

        result: list[Collection] = []
        index = start
        while index < len(favorites) and len(result) < limit:
            favorite = favorites[index]
            index += 1
            collection = self._repo.find_collection(favorite.collection_id)
            if collection is None:
                continue
            if validation.can_read(
                collection,
                caller.user_id,
                is_tenant_admin=caller.is_tenant_admin,
                team_roles=caller.team_roles,
            ):
                result.append(collection)

        next_cursor = str(index) if index < len(favorites) else None
        return result, next_cursor

    # -- rules -------------------------------------------------------------

    def create_rule(
        self,
        collection_id: str,
        caller: Caller,
        *,
        name: str,
        rule_type: str,
        conditions: list[dict[str, Any]],
        logical_operator: str = "AND",
        is_active: bool = True,
        semantic_query: str | None = None,
        semantic_threshold: float | None = None,
    ) -> CollectionRule:
        """Attach a dynamic-membership rule to a collection."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        from domain.models import RuleType

        if rule_type not in {r.value for r in RuleType}:
            raise CollectionValidationError("Unknown rule type", field="ruleType")
        if rule_type == RuleType.SEMANTIC.value:
            # Semantic rules are deferred — they need an embeddings
            # provider and a hybrid/semantic search profile.
            raise CollectionValidationError(
                "Semantic rules are not available yet", field="ruleType"
            )

        validation.validate_rule_conditions(conditions, logical_operator)
        existing = self._repo.list_rules(collection_id)
        validation.validate_rule_capacity(len(existing))

        now = get_current_timestamp()
        rule = CollectionRule(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            rule_id=str(uuid.uuid4()),
            name=validation.validate_name(name),
            rule_type=rule_type,
            is_active=is_active,
            conditions=[RuleCondition(**c) for c in conditions],
            logical_operator=logical_operator,
            semantic_query=semantic_query,
            semantic_threshold=semantic_threshold,
            created_at=now,
            created_by=caller.user_id,
            updated_at=now,
        )
        return self._repo.put_rule(rule)

    def list_rules(self, collection_id: str, caller: Caller) -> list[CollectionRule]:
        """Rules attached to a collection."""
        self.get_collection(collection_id, caller)
        return self._repo.list_rules(collection_id)

    def update_rule(
        self,
        collection_id: str,
        rule_id: str,
        updates: dict[str, Any],
        caller: Caller,
    ) -> CollectionRule:
        """Update a rule's conditions, operator, name, or active flag.

        The rule id and its collection are immutable; everything else about the
        predicate may change. A changed predicate takes effect on the next
        evaluation (scheduled or manual) — this call does not re-evaluate, so a
        caller wanting immediate effect follows with ``evaluate_now``.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        existing = self._repo.get_rule(collection_id, rule_id)
        if existing is None:
            raise RuleNotFoundError()

        from domain.models import RuleType

        data = existing.model_dump()

        if "name" in updates:
            data["name"] = validation.validate_name(updates["name"])
        if "rule_type" in updates:
            rule_type = updates["rule_type"]
            if rule_type not in {r.value for r in RuleType}:
                raise CollectionValidationError("Unknown rule type", field="ruleType")
            if rule_type == RuleType.SEMANTIC.value:
                raise CollectionValidationError(
                    "Semantic rules are not available yet", field="ruleType"
                )
            data["rule_type"] = rule_type
        if "is_active" in updates:
            data["is_active"] = bool(updates["is_active"])

        # Conditions and operator validate together — an operator change alone
        # still has to be legal for the existing conditions.
        conditions = updates.get("conditions")
        logical_operator = updates.get("logical_operator", data["logical_operator"])
        if conditions is not None:
            validation.validate_rule_conditions(conditions, logical_operator)
            data["conditions"] = conditions
            data["logical_operator"] = logical_operator
        elif "logical_operator" in updates:
            existing_conditions = [c.model_dump() for c in existing.conditions]
            validation.validate_rule_conditions(existing_conditions, logical_operator)
            data["logical_operator"] = logical_operator

        data["updated_at"] = get_current_timestamp()
        return self._repo.put_rule(CollectionRule(**data))

    def preview_rule(
        self,
        collection_id: str,
        caller: Caller,
        *,
        conditions: list[dict[str, Any]],
        logical_operator: str = "AND",
        rule_type: str = "composite",
        matcher: Any = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Preview what a rule would match, without touching membership.

        ``matcher`` is a callable ``(tenant_id, rule) -> set[str]`` supplied by the
        route (it owns the search client). Keeping it injected leaves this method
        free of any search dependency and makes the "never mutates" property
        obvious: nothing here writes.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "read")

        from domain.models import RuleType

        if rule_type not in {r.value for r in RuleType}:
            raise CollectionValidationError("Unknown rule type", field="ruleType")
        if rule_type == RuleType.SEMANTIC.value:
            raise CollectionValidationError(
                "Semantic rules are not available yet", field="ruleType"
            )
        validation.validate_rule_conditions(conditions, logical_operator)

        candidate = CollectionRule(
            tenant_id=collection.tenant_id,
            collection_id=collection_id,
            rule_id="preview",
            name="preview",
            rule_type=rule_type,
            conditions=[RuleCondition(**c) for c in conditions],
            logical_operator=logical_operator,
        )

        if matcher is None:
            # No search backend available: report honestly rather than implying
            # zero matches is a real answer.
            return {
                "total_matches": 0,
                "sample": [],
                "excluded_count": 0,
                "evaluated": False,
            }

        matched: set[str] = set(matcher(collection.tenant_id, candidate))
        # Exclusions are keyed by item key; a rule matches whole assets (``ASSET#{id}``).
        excluded_ids = {
            key.removeprefix("ASSET#")
            for key in self._repo.list_exclusions(collection_id)
            if key.startswith("ASSET#")
        }
        eligible = sorted(matched - excluded_ids)
        return {
            "total_matches": len(eligible),
            "sample": eligible[:limit],
            "excluded_count": len(matched & excluded_ids),
            "evaluated": True,
        }

    def evaluate_now(
        self,
        collection_id: str,
        caller: Caller,
        *,
        matcher: Any = None,
    ) -> dict[str, Any]:
        """Trigger an immediate evaluation of a collection's rules.

        Guarded by a short-lived lease so a double-click (or two operators)
        cannot run two reconciliations concurrently — the second gets
        ``RULE_EVALUATION_IN_PROGRESS`` (429) rather than racing the first.
        """
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")

        if collection.membership_type == MembershipType.MANUAL.value:
            raise CollectionValidationError(
                "Only dynamic or hybrid collections have rules to evaluate"
            )

        rules = [r for r in self._repo.list_rules(collection_id) if r.is_active]
        if not rules:
            return {"added": 0, "removed": 0, "total_matches": 0, "evaluated": False}

        if not self._repo.acquire_evaluation_lease(collection_id, caller.user_id):
            raise RuleEvaluationInProgressError()

        try:
            if matcher is None:
                # No search backend: an empty match set would read as "nothing
                # matches any more" and remove every rule-added asset. Report
                # not-evaluated instead, exactly as preview_rule does.
                logger.warning(
                    "Rule matching unavailable — evaluation skipped",
                    extra={"collection_id": collection_id},
                )
                return {
                    "added": 0,
                    "removed": 0,
                    "total_matches": 0,
                    "evaluated": False,
                }

            # Shared with the evaluator worker so the two cannot drift.
            unevaluable = list(rule_matching.unevaluable_rule_ids(rules))
            skip = set(unevaluable)

            matched: set[str] = set()
            per_rule_counts: dict[str, int] = {}
            for rule in rules:
                if rule.rule_id in skip:
                    continue
                try:
                    rule_matches = set(matcher(collection.tenant_id, rule))
                except rule_matching.RuleMatchTruncatedError:
                    # The match set is partial, so reconciling it would delete
                    # every match beyond the cap. Report not-evaluated, exactly as
                    # for a rule this build cannot evaluate.
                    logger.warning(
                        "Rule match set truncated — evaluation skipped",
                        extra={"collection_id": collection_id, "rule_id": rule.rule_id},
                    )
                    unevaluable.append(rule.rule_id)
                    skip.add(rule.rule_id)
                    continue
                per_rule_counts[rule.rule_id] = len(rule_matches)
                matched |= rule_matches

            if unevaluable:
                # Report not-evaluated rather than reconciling a partial set —
                # the same choice as the no-matcher branch above. Not an error:
                # a deferred rule type is a permanent condition, so raising would
                # make the collection fail on every attempt forever.
                logger.warning(
                    "Collection has rules that cannot be evaluated yet — "
                    "reconciliation skipped to avoid removing their assets",
                    extra={
                        "collection_id": collection_id,
                        "unevaluable_rules": len(unevaluable),
                    },
                )
                return {
                    "added": 0,
                    "removed": 0,
                    "total_matches": 0,
                    "evaluated": False,
                }

            stats = self.reconcile_rule_membership(collection_id, matched, actor=caller.user_id)
            now = get_current_timestamp()
            for rule in rules:
                if rule.rule_id not in per_rule_counts:
                    # Never evaluated — stamping last_evaluated_at would report a
                    # rule as freshly evaluated with 0 matches.
                    continue
                # Each rule records its OWN match count; the union would
                # misreport every rule as matching everything.
                self._repo.put_rule(
                    rule.model_copy(
                        update={
                            "last_evaluated_at": now,
                            "match_count": per_rule_counts[rule.rule_id],
                        }
                    )
                )
            # The stats are collection-wide, so attributing them to rules[0]
            # would misreport a multi-rule evaluation as one rule's work. Name a
            # single rule only when a single rule produced the result.
            single_rule = rules[0] if len(rules) == 1 else None
            self._emit(
                DynamicRuleEvaluated(
                    collection_id=collection_id,
                    tenant_id=collection.tenant_id,
                    rule_id=single_rule.rule_id if single_rule else "",
                    rule_name=single_rule.name if single_rule else f"{len(rules)} rules",
                    assets_added=stats["added"],
                    assets_removed=stats["removed"],
                    total_matches=len(matched),
                    triggered_by="manual",
                )
            )
            return {**stats, "total_matches": len(matched), "evaluated": True}
        finally:
            # Always release: a crashed evaluation must not wedge the collection
            # until the lease TTL expires.
            self._repo.release_evaluation_lease(collection_id)

    def delete_rule(self, collection_id: str, rule_id: str, caller: Caller) -> bool:
        """Detach a rule. Rule-added assets stay in the collection."""
        collection = self._repo.get_collection(collection_id)
        self._authorize(collection, caller, "edit")
        return self._repo.delete_rule(collection_id, rule_id)

    def reconcile_rule_membership(
        self,
        collection_id: str,
        matched_asset_ids: set[str],
        *,
        actor: str = "system",
    ) -> dict[str, int]:
        """Bidirectionally reconcile a dynamic collection against rule matches.

        * **Adds** matched assets that are not members and not excluded.
        * **Removes** rule-added members that no longer match.
        * **Never** removes manually-added assets (hybrid base set is stable).
        * **Never** re-adds excluded assets (the Q3 tombstones).

        Returns ``{"added": n, "removed": n}``.
        """
        collection = self._repo.get_collection(collection_id)
        excluded = self._repo.list_exclusions(collection_id)
        current_all = self._repo.list_all_item_keys(collection_id)
        rule_added = self._repo.list_rule_added_item_keys(collection_id)

        # Rules add WHOLE assets only (``rule_matching`` documents why), so a matched
        # asset is the item ``ASSET#{id}``; a manually-added segment of the same asset
        # is a different key and is never touched here.
        matched_keys = {f"ASSET#{asset_id}": asset_id for asset_id in matched_asset_ids}
        eligible = set(matched_keys) - excluded
        to_add = eligible - current_all
        to_remove = rule_added - eligible

        now = get_current_timestamp()
        added = 0
        position = self._repo.max_position(collection_id)
        for key in sorted(to_add):
            asset_id = matched_keys[key]
            position += POSITION_STEP
            item = CollectionItem(
                tenant_id=collection.tenant_id,
                collection_id=collection_id,
                ref={"kind": "asset", "assetId": asset_id},
                ref_key=key,
                added_at=now,
                added_by=actor,
                added_via=AddedVia.RULE.value,
                position=position,
            )
            if self._repo.add_item(item):
                added += 1
                self._emit(
                    CollectionItemAdded(
                        collection_id=collection_id,
                        tenant_id=collection.tenant_id,
                        ref=item.ref,
                        ref_key=key,
                        asset_id=asset_id,
                        added_by=actor,
                        added_via=AddedVia.RULE.value,
                    )
                )
            else:
                position -= POSITION_STEP

        removed_keys: list[str] = []
        for key in sorted(to_remove):
            if self._repo.remove_item(collection_id, key):
                removed_keys.append(key)
        removed = len(removed_keys)
        if removed_keys:
            self._emit(
                CollectionItemsRemoved(
                    collection_id=collection_id,
                    tenant_id=collection.tenant_id,
                    ref_keys=removed_keys,
                    asset_ids=[k.removeprefix("ASSET#") for k in removed_keys],
                    removed_by=actor,
                    removed_via=AddedVia.RULE.value,
                )
            )

        delta = added - removed
        if delta:
            self._repo.adjust_counts(collection_id, asset_delta=delta)

        if added or removed:
            # Rule evaluation is the case where a live view most needs to update
            # itself: nothing the user did caused the change.
            self._emit_realtime(
                tenant_id=collection.tenant_id,
                collection_id=collection_id,
                message_type="collections.rule_evaluated",
                payload={
                    "added": added,
                    "removed": removed,
                    "assetCount": max(collection.asset_count + delta, 0),
                },
            )

        return {"added": added, "removed": removed}

    # -- collection types --------------------------------------------------

    def seed_default_type(self, tenant_id: str) -> bool:
        """Ensure the seeded ``default`` system type exists."""
        return self._repo.create_collection_type_if_absent(
            CollectionType(
                tenant_id=tenant_id,
                type_id=DEFAULT_COLLECTION_TYPE_ID,
                name="Default",
                description="Default collection type",
                icon="folder",
                is_system=True,
                created_at=get_current_timestamp(),
                created_by="system",
                updated_at=get_current_timestamp(),
            )
        )

    def create_collection_type(
        self,
        *,
        tenant_id: str,
        type_id: str,
        name: str,
        caller: Caller,
        description: str | None = None,
        icon: str | None = None,
        color: str | None = None,
        schema_id: str | None = None,
        allowed_asset_types: list[str] | None = None,
        default_metadata: dict[str, Any] | None = None,
    ) -> CollectionType:
        """Create a custom collection type."""
        if not type_id or not type_id.strip():
            raise CollectionValidationError("typeId is required", field="typeId")
        if self._repo.get_collection_type(type_id) is not None:
            raise NameConflictError(f"Collection type '{type_id}' already exists")

        now = get_current_timestamp()
        collection_type = CollectionType(
            tenant_id=tenant_id,
            type_id=type_id.strip(),
            name=validation.validate_name(name),
            description=validation.validate_description(description),
            icon=icon,
            color=color,
            schema_id=schema_id,
            allowed_asset_types=allowed_asset_types or [],
            default_metadata=default_metadata or {},
            is_system=False,
            created_at=now,
            created_by=caller.user_id,
            updated_at=now,
        )
        created = self._repo.put_collection_type(collection_type)
        self._emit(
            CollectionTypeCreated(
                tenant_id=tenant_id,
                type_id=created.type_id,
                name=created.name,
                performed_by=caller.user_id,
            )
        )
        return created

    def update_collection_type(
        self, type_id: str, updates: dict[str, Any], caller: Caller, tenant_id: str
    ) -> CollectionType:
        """Update a custom collection type (system types are read-only)."""
        existing = self._repo.get_collection_type(type_id)
        if existing is None:
            raise CollectionTypeNotFoundError()
        if existing.is_system:
            raise CollectionValidationError("System collection types cannot be modified")

        data = existing.model_dump()
        for key in (
            "name",
            "description",
            "icon",
            "color",
            "schema_id",
            "allowed_asset_types",
            "default_metadata",
        ):
            if key in updates:
                data[key] = updates[key]
        if "name" in updates:
            data["name"] = validation.validate_name(updates["name"])
        data["updated_at"] = get_current_timestamp()

        updated = self._repo.put_collection_type(CollectionType(**data))
        self._emit(
            CollectionTypeUpdated(tenant_id=tenant_id, type_id=type_id, performed_by=caller.user_id)
        )
        return updated

    def list_collection_types(self) -> list[CollectionType]:
        """All collection types available to the tenant.

        Seeds the ``default`` system type first, for the same reason
        ``create_collection`` does: a tenant that has never created a collection
        would otherwise get an empty list, leaving the UI's type picker blank and
        offering no way forward.
        """
        types = self._repo.list_collection_types()
        if not any(t.type_id == DEFAULT_COLLECTION_TYPE_ID for t in types):
            self.seed_default_type(self._repo.tenant_id)
            types = self._repo.list_collection_types()
        return types

    def get_collection_type(self, type_id: str) -> CollectionType:
        """Fetch one collection type, or raise ``COLLECTION_TYPE_NOT_FOUND``."""
        collection_type = self._repo.get_collection_type(type_id)
        if collection_type is None:
            raise CollectionTypeNotFoundError()
        return collection_type

    def delete_collection_type(self, type_id: str, caller: Caller, tenant_id: str) -> bool:
        """Delete a custom type (blocked for system types and types in use)."""
        existing = self._repo.get_collection_type(type_id)
        if existing is None:
            raise CollectionTypeNotFoundError()
        if existing.is_system:
            raise CollectionValidationError("System collection types cannot be deleted")

        # Page to exhaustion: checking only the first page could delete a type
        # that a later collection still references, orphaning that collection's
        # type binding.
        cursor: str | None = None
        while True:
            collections, cursor = self._repo.list_collections(limit=200, cursor=cursor)
            if any(c.collection_type_id == type_id for c in collections):
                raise CollectionTypeInUseError("Reassign or delete collections of this type first")
            if not cursor:
                break

        deleted = self._repo.delete_collection_type(type_id)
        if deleted:
            self._emit(
                CollectionTypeDeleted(
                    tenant_id=tenant_id, type_id=type_id, performed_by=caller.user_id
                )
            )
        return deleted
