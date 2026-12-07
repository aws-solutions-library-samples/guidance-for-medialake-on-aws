"""Users Service repository — DynamoDB operations.

Key patterns:
    Profile seed:  PK=TENANT#{tenantId}#USER#{userId}  SK=PROFILE
                   (written at user creation; read and edited by the Me service)
    Membership:    PK=USER#{userId}  SK=MEMBERSHIP#TENANT#{tenantId}
                   GSI1PK=TENANT#{tenantId}  GSI1SK=MEMBER#{userId}
    Active tenant: PK=USER#{userId}  SK=ACTIVE_TENANT

This module also ships in the users domain layer for background workers (the
tenant-erasure worker), so it must not import the API bundle's ``models``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key

from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.membership import MembershipStore
from shared_utilities.membership_projection import (
    MIRROR_VERSION,
    PENDING_USER_STATUSES,
    identity_projection,
    new_membership_projection,
)
from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)

TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")

# Domain-specific DynamoDB keys to strip from raw items before hydration.
# entity_type is a discriminator column (snake_case per refactor);
# structural keys (PK, SK, GSI*PK/SK) are handled by the default set in
# shared_utilities.dynamo_utils.
_USERS_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})

# ---------------------------------------------------------------------------
# Tenant user-list read model (see UserRepository.list_tenant_users)
# ---------------------------------------------------------------------------

# The list row's shape (pending statuses, MIRROR_VERSION, search_text) is shared
# with every other membership writer: shared_utilities.membership_projection.
# The names stay importable from here for this module's callers and tests.

#: How long a pending (invited, not yet signed in) membership's mirrored status
#: is trusted before the list re-reads it from Cognito.
PENDING_RESYNC_SECONDS = 300

# DynamoDB applies FilterExpression AFTER reading a page, so a filtered Query can
# return far fewer than `Limit` items while still having more matches further in.
# We loop to fill the requested page; this bounds that loop so a filter matching
# almost nothing in a large tenant can't turn one request into an unbounded scan.
# On hitting the cap we return a short page WITH a cursor, so the caller keeps
# paging rather than being told (falsely) that there is nothing more.
_MAX_FILTER_QUERY_PAGES = 10

# Attributes that make up the ExclusiveStartKey for a GSI1 query: a GSI cursor
# needs the index keys AND the base-table keys.
_GSI1_CURSOR_KEYS: tuple[str, ...] = ("GSI1PK", "GSI1SK", "PK", "SK")


def _get_dynamodb_resource():
    """Get DynamoDB resource with optional local endpoint."""
    endpoint_url = os.environ.get("DYNAMODB_ENDPOINT_URL")
    if endpoint_url:
        return boto3.resource("dynamodb", endpoint_url=endpoint_url)
    return boto3.resource("dynamodb")


# Module-level singleton — initialized once per cold start
_dynamodb = _get_dynamodb_resource()


def _user_pk(tenant_id: str, user_id: str) -> str:
    """Build tenant-partitioned PK: TENANT#{tenantId}#USER#{userId}."""
    return f"TENANT#{tenant_id}#USER#{user_id}"


class UserRepository:
    """Users-table operations for user administration.

    Owns the membership rows and their identity mirror, the profile seed, and
    the cascade/erasure deletes. Key layout is in the module docstring.
    """

    def __init__(self, table_name: str | None = None, tenant_id: str = ""):
        self._dynamodb = _dynamodb
        self._table_name = table_name or TABLE_NAME
        self._table = self._dynamodb.Table(self._table_name)
        # Membership and active-tenant rows are written only through the store.
        self.memberships = MembershipStore(self._table)
        self.tenant_id = tenant_id

    # =========================================================================
    # Profile Operations
    # =========================================================================

    def save_profile(
        self,
        user_id: str,
        display_name: str,
        email: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Create or update the profile row without a prior read.

        One ``update_item``: ``created_at``, ``tenant_id`` and ``email``
        are set only when absent (``if_not_exists``), ``display_name`` and
        ``updated_at`` always, and attributes this method does not own
        (``avatar_url``) are never touched. The previous read-then-``put_item``
        rebuilt the whole row from a read that returned ``None`` on failure,
        dropping the avatar and resetting ``created_at``.
        """
        now = datetime.now(UTC).isoformat()
        effective_tenant = tenant_id or self.tenant_id

        names = {"#dn": "display_name", "#ua": "updated_at", "#ca": "created_at"}
        values: dict[str, Any] = {
            ":dn": display_name,
            ":now": now,
            ":uid": user_id,
            ":tenant": effective_tenant,
            ":et": "USER_PROFILE",
        }
        sets = [
            "#dn = :dn",
            "#ua = :now",
            "#ca = if_not_exists(#ca, :now)",
            "user_id = :uid",
            "tenant_id = if_not_exists(tenant_id, :tenant)",
            "entity_type = :et",
        ]
        if email:
            values[":email"] = email
            sets.append("email = if_not_exists(email, :email)")

        response = self._table.update_item(
            Key={"PK": _user_pk(effective_tenant, user_id), "SK": "PROFILE"},
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return strip_dynamo_keys(response.get("Attributes", {}), _USERS_EXTRA_KEYS)

    # =========================================================================
    # Cascade Delete
    # =========================================================================

    def cascade_delete_user(self, tenant_id: str, user_id: str) -> int:
        """Delete every DynamoDB record for a user whose global identity is gone.

        Deletes the tenant-scoped records (``TENANT#{t}#USER#{u}``: PROFILE,
        SETTINGS, FAV#*) for ``tenant_id`` and every user-centric identity row
        (``PK=USER#{u}``: all ``MEMBERSHIP#TENANT#*`` rows and the
        ``ACTIVE_TENANT`` pointer). Only call this after the Cognito principal
        has been deleted: a surviving membership would keep the pre-token path
        resolving a tenant for a principal that no longer exists.

        Read and delete failures propagate. Swallowing them returned a partial
        count that the API reported as a completed delete.

        Returns count of deleted records.
        """
        count = self._delete_partition(_user_pk(tenant_id, user_id))
        count += self.memberships.purge_user(user_id)
        return count

    def delete_tenant_member_rows(self, tenant_id: str, user_id: str) -> int:
        """Remove ONE tenant's records for a user, leaving other tenants untouched.

        Used when the Cognito identity is already gone (deleted out of band) and
        the caller's tenant still holds rows for it. Deletes the tenant-scoped
        partition, the caller tenant's membership row, and the ``ACTIVE_TENANT``
        pointer only if it still points at this tenant (conditional, so a
        concurrent switch to another tenant is not undone).

        Returns count of deleted records.
        """
        count = self._delete_partition(_user_pk(tenant_id, user_id))
        had_pointer = self.memberships.get_active_tenant(user_id) == tenant_id
        if self.memberships.remove(user_id, tenant_id):
            count += 1
        if had_pointer and self.memberships.get_active_tenant(user_id) is None:
            count += 1
        return count

    def clear_active_tenant_if(self, user_id: str, tenant_id: str) -> bool:
        """Delete the ``ACTIVE_TENANT`` pointer only if it still names ``tenant_id``."""
        return self.memberships.clear_active_tenant_if(user_id, tenant_id)

    def _delete_partition(self, pk: str) -> int:
        """Delete every item under one partition key, paginating. Errors propagate."""
        count = 0
        last_key = None
        while True:
            query_params: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(pk)}
            if last_key:
                query_params["ExclusiveStartKey"] = last_key
            response = self._table.query(**query_params)
            for item in response.get("Items", []):
                self._table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                count += 1
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return count

    # ------------------------------------------------------------------
    # Membership reads (authorization source for tenant-admin operations)
    # ------------------------------------------------------------------

    def get_tenant_membership(self, user_id: str, tenant_id: str) -> dict[str, Any] | None:
        """The user's membership row in ``tenant_id``, or None when there is none.

        This, not the user's ``custom:tenant_id`` Cognito attribute, is what
        decides whether a tenant admin may act on a user. Strongly consistent.
        """
        return self.memberships.get(user_id, tenant_id)

    def list_membership_tenant_ids(self, user_id: str) -> list[str]:
        """Every tenant the user holds a membership row in, any status."""
        return self.memberships.tenant_ids_for_user(user_id)

    # ------------------------------------------------------------------
    # Tenant membership (a user is always created within a tenant)
    # ------------------------------------------------------------------

    def add_tenant_membership(
        self,
        user_id: str,
        tenant_id: str,
        role: str = "viewer",
        invited_by: str | None = None,
        email: str | None = None,
        given_name: str | None = None,
        family_name: str | None = None,
        enabled: bool | None = None,
        user_status: str | None = None,
    ) -> None:
        """Write the user's tenant-membership row at creation time.

        Through the membership store, so the row has the one canonical shape
        (role, status, GSI1 member index) that pre-token minting and the tenants
        API read. The identity projection is set in the same write, so a new
        user is listable immediately.

        Idempotent: an existing membership is left as is. Any other fault
        propagates so the caller can fail user creation closed.
        """
        projection: dict[str, Any] = {}
        if email is not None:
            # The complete list row, so the user is listable without a repair.
            # Created pending, so it carries no sync stamp: the list's read-repair
            # re-reads it once the user signs in and flips it to CONFIRMED.
            projection = new_membership_projection(
                email=email,
                given_name=given_name,
                family_name=family_name,
                enabled=True if enabled is None else enabled,
                user_status=user_status or "FORCE_CHANGE_PASSWORD",
            )
        created = self.memberships.ensure(
            user_id, tenant_id, role=role, invited_by=invited_by, projection=projection
        )
        if not created:
            logger.info(
                "Tenant membership already exists — idempotent no-op",
                extra={"user_id": user_id, "tenant_id": tenant_id},
            )

    # ------------------------------------------------------------------
    # Tenant user-list read model (GSI1 membership index)
    # ------------------------------------------------------------------

    def list_tenant_users(
        self,
        tenant_id: str,
        limit: int = 50,
        next_token: str | None = None,
        q: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Page a tenant's users from the GSI1 membership index.

        This is the authoritative tenant user list. The previous implementation
        paged Cognito's ``ListUsers`` (pool-wide) and then dropped non-tenant
        users in Python, which made ``pageSize`` a lie: a 50-user Cognito page
        could yield 3 rows for the tenant, and ``hasMore`` tracked Cognito's
        cursor rather than the tenant's set, so the caller could not page
        honestly. ``GSI1PK=TENANT#{t}`` / ``GSI1SK=MEMBER#{u}`` is already the
        tenant-scoped membership index (see :meth:`_list_member_ids`), so the
        tenant scope becomes a key condition and the cursor becomes real.

        The identity attributes this filters and returns (``email``,
        ``given_name``, ``family_name``, ``enabled``, ``user_status``) are
        mirrored onto the membership row by :meth:`update_user_read_model`,
        because a DynamoDB filter can only see attributes on the row it reads.

        Rows without ``email`` are excluded: that means either not-yet-hydrated
        or orphaned (membership row whose Cognito identity is gone). Excluding
        them at the source keeps the page size honest, and matches the old
        behaviour where a user absent from Cognito never appeared.

        Args:
            tenant_id: Tenant whose members to list.
            limit: Page size — how many matching users to return.
            next_token: Opaque cursor from a previous call.
            q: Case-insensitive substring matched against name + email.
            status: One of ``enabled``, ``disabled``, ``pending``. Anything
                else (including ``ALL``/None) applies no status filter.

        Returns:
            ``{"users": [raw rows], "nextToken": str | None}``.
        """
        filters = Attr("email").exists()
        if q and q.strip():
            filters = filters & Attr("search_text").contains(q.strip().lower())
        if status == "enabled":
            filters = filters & Attr("enabled").eq(True)
        elif status == "disabled":
            filters = filters & Attr("enabled").eq(False)
        elif status == "pending":
            filters = filters & Attr("user_status").is_in(list(PENDING_USER_STATUSES))

        collected: list[dict[str, Any]] = []
        last_key = _tenant_member_cursor(next_token, tenant_id) if next_token else None
        pages = 0

        while True:
            params: dict[str, Any] = {
                "IndexName": "GSI1",
                "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}")
                & Key("GSI1SK").begins_with("MEMBER#"),
                "FilterExpression": filters,
                "Limit": limit,
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self._table.query(**params)
            collected.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            pages += 1
            if len(collected) >= limit or not last_key or pages >= _MAX_FILTER_QUERY_PAGES:
                break

        page = collected[:limit]
        if len(collected) > limit:
            # We over-read past the page boundary, so the index's own
            # LastEvaluatedKey points too far ahead. Resume from the last row
            # actually returned instead, or those extra rows would be skipped.
            cursor_key: dict[str, Any] | None = {
                k: page[-1][k] for k in _GSI1_CURSOR_KEYS if k in page[-1]
            }
        else:
            cursor_key = last_key

        return {"users": page, "nextToken": encode_cursor(cursor_key)}

    def update_user_read_model(
        self,
        user_id: str,
        tenant_id: str,
        *,
        email: str | None,
        given_name: str | None,
        family_name: str | None,
        enabled: bool,
        user_status: str,
        created_at: str | None = None,
        keep_existing: frozenset[str] = frozenset({"enabled"}),
    ) -> bool:
        """Mirror a user's identity attributes onto their membership row.

        The membership row is what GSI1 indexes, so it is the only row a tenant
        user-list query can filter on. Writes the complete list row. Never
        creates a membership. Returns False when there is none.

        ``keep_existing`` names fields written only when the row has none yet
        (``if_not_exists``, atomic with the rest of the write). A caller passes
        the identity it read before its own Cognito call, so a concurrent change
        to one of these fields would otherwise be overwritten with a stale
        value. ``enabled`` is kept by default: the enable/disable path is the
        only writer that owns it and passes a ``keep_existing`` without it.
        """
        fields = identity_projection(
            email=email,
            given_name=given_name,
            family_name=family_name,
            enabled=enabled,
            user_status=user_status,
            # Overwritten, not kept: a refresh exists to correct it.
            created_at=created_at,
        )
        updated = self.memberships.update_projection(
            user_id, tenant_id, fields, if_absent=set(keep_existing) & set(fields)
        )
        if not updated:
            logger.info(
                "No tenant membership to sync identity onto",
                extra={"user_id": user_id, "tenant_id": tenant_id},
            )
        return updated

    def set_member_enabled(self, user_id: str, tenant_id: str, enabled: bool) -> None:
        """Write through an enable/disable to the membership read model.

        Without this the list's Status column and ``status`` filter would keep
        serving the pre-toggle value. A missing membership row is a no-op (there
        is nothing to mirror onto); any other failure propagates so the caller
        reports it and the idempotent operation can be retried, rather than
        returning success over a stale list.
        """
        self.update_member_mirror(user_id, tenant_id, {"enabled": enabled})

    def update_member_mirror(self, user_id: str, tenant_id: str, fields: dict[str, Any]) -> bool:
        """SET identity-projection attributes on an existing membership row.

        Never creates a membership; returns False when there is none.
        """
        if not fields:
            return True
        return self.memberships.update_projection(
            user_id,
            tenant_id,
            {**fields, "identity_synced_at": datetime.now(UTC).isoformat()},
        )

    def list_members_needing_mirror_refresh(self, tenant_id: str, limit: int) -> list[str]:
        """User ids in the tenant whose identity mirror is missing or out of date.

        Drives the read-repair in ``UsersService._refresh_tenant_read_model``, and
        catches three cases:

        * **Missing** — a membership written by a path that does not populate the
          mirror (the bootstrap seed and admin provisioning tools write only the
          membership row plus the tenant pointer). Those rows carry no ``email``,
          and :meth:`list_tenant_users` excludes them, so without this they would
          never appear in the list at all. This is ongoing, not a one-off: such
          rows are still being created today.
        * **Stale** — a mirror written under an older ``MIRROR_VERSION``. Bumping
          that constant is how the mirror's contents get corrected, so a row on an
          old version is rewritten from Cognito once and then left alone.
        * **Pending** — a row whose mirrored ``user_status`` is still a pending
          value (:data:`PENDING_USER_STATUSES`: invited, not yet signed in). This
          is the one status that CHANGES without any admin action: when the user
          accepts the invite and first signs in, Cognito flips ``UserStatus`` from
          ``FORCE_CHANGE_PASSWORD`` to ``CONFIRMED``, but nothing writes that back
          to the mirror. Without this arm the row keeps ``email`` and the current
          ``mirror_version``, so the other two arms consider it converged and the
          user shows "Pending" forever even after logging in. Flagging pending rows
          makes the next :meth:`UsersService._refresh_tenant_read_model` re-read
          Cognito and write through ``CONFIRMED``. It self-corrects existing stale
          rows with no ``MIRROR_VERSION`` bump. The extra Cognito reads are bounded
          — only genuinely-pending users qualify, a small and shrinking set (each
          converges permanently on first login) — and re-reading a volatile status
          against its source of truth is exactly the freshness the list needs.

        The absent-attribute arm is required: DynamoDB evaluates a comparison
        against a missing attribute as false, so ``mirror_version <> :v`` alone
        would silently skip every row written before the field existed.

        Capped so a large unconverged tenant repairs over several requests rather
        than timing one out.

        Each Query is bounded the same way :meth:`list_tenant_users` bounds its own
        filtered scan — a ``Limit`` plus a page cap — and for the same reason, which
        matters MORE here than there. The filter matches almost nothing in a healthy
        tenant, and DynamoDB applies it only after reading a page, so an unbounded
        loop walked the whole tenant partition on every list request precisely when
        there was no repair work to do. A converged tenant is the common case.
        """
        stale = Attr("email").not_exists() | Attr("mirror_version").not_exists()
        stale = stale | Attr("mirror_version").ne(MIRROR_VERSION)
        # A pending status can still change in Cognito (invite accepted → CONFIRMED
        # on first login), so a pending row is never "converged": re-read it until
        # it leaves the pending set. But not on every list: a tenant with many
        # outstanding invitations paid one AdminGetUser per pending user per page
        # view. Re-check a pending row only once its last sync is older than
        # PENDING_RESYNC_SECONDS (ISO timestamps compare lexically).
        cutoff = (datetime.now(UTC) - timedelta(seconds=PENDING_RESYNC_SECONDS)).isoformat()
        pending_due = Attr("user_status").is_in(list(PENDING_USER_STATUSES)) & (
            Attr("identity_synced_at").not_exists() | Attr("identity_synced_at").lt(cutoff)
        )
        stale = stale | pending_due

        user_ids: list[str] = []
        last_key: dict[str, Any] | None = None
        pages = 0
        while len(user_ids) < limit:
            params: dict[str, Any] = {
                "IndexName": "GSI1",
                "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}")
                & Key("GSI1SK").begins_with("MEMBER#"),
                "FilterExpression": stale,
                "ProjectionExpression": "user_id",
                "Limit": limit,
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self._table.query(**params)
            for item in response.get("Items", []):
                uid = item.get("user_id")
                if uid:
                    user_ids.append(uid)
            last_key = response.get("LastEvaluatedKey")
            pages += 1
            if not last_key or pages >= _MAX_FILTER_QUERY_PAGES:
                break
        return user_ids[:limit]

    # ------------------------------------------------------------------
    # Tenant cascade erasure (the cascade contract subscriber)
    # ------------------------------------------------------------------

    def find_tenant_orphans(self, tenant_id: str) -> list[str]:
        """Members of ``tenant_id`` who belong to no other tenant.

        Read-only, so the deprovision worker can delete those identities BEFORE
        any membership row is removed. Once a row is gone the user drops out of
        the tenant's member index, so a retry after a failed identity delete
        would never find them again. Read errors propagate: an unknown
        count is never treated as "orphaned".
        """
        return [
            user_id
            for user_id in self._list_member_ids(tenant_id)
            if set(self.list_membership_tenant_ids(user_id)) <= {tenant_id}
        ]

    def erase_tenant_user_data(self, tenant_id: str) -> int:
        """Delete every member's tenant-scoped partition (``TENANT#{t}#USER#{u}``).

        That partition holds the profile seed and the Me service's settings,
        favorites, recent assets and saved searches for this tenant. Run before
        :meth:`erase_tenant_memberships`: the member index is how the users are
        found. Idempotent; errors propagate so the worker does not ack.

        Returns count of deleted records.
        """
        return sum(
            self._delete_partition(_user_pk(tenant_id, user_id))
            for user_id in self._list_member_ids(tenant_id)
        )

    def erase_tenant_memberships(self, tenant_id: str) -> int:
        """Delete every membership row of ``tenant_id``; return how many.

        Rows are ``PK=USER#{u}, SK=MEMBERSHIP#TENANT#{t}``, found through the
        ``GSI1PK=TENANT#{t}`` member index. An ``ACTIVE_TENANT`` pointer still
        aimed at the tenant is cleared conditionally, so a concurrent switch to
        another tenant survives. Idempotent per row. Call
        :meth:`find_tenant_orphans` first: after this, the members are no longer
        discoverable through the index.
        """
        deleted = 0
        for user_id in self._list_member_ids(tenant_id):
            # remove() also clears a pointer that still names this tenant.
            self.memberships.remove(user_id, tenant_id)
            deleted += 1
        return deleted

    def _list_member_ids(self, tenant_id: str) -> list[str]:
        """All user ids with a membership in the tenant (paginated GSI1 query)."""
        user_ids: list[str] = []
        last_key = None
        while True:
            params: dict[str, Any] = {
                "IndexName": "GSI1",
                "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}")
                & Key("GSI1SK").begins_with("MEMBER#"),
                "ProjectionExpression": "user_id",
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self._table.query(**params)
            for item in response.get("Items", []):
                uid = item.get("user_id")
                if uid:
                    user_ids.append(uid)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
        return user_ids


def _tenant_member_cursor(token: str, tenant_id: str) -> dict[str, Any]:
    """Decode a ``list_tenant_users`` cursor and check it belongs to ``tenant_id``.

    The cursor is client-supplied and becomes ``ExclusiveStartKey``. A crafted
    one could name another tenant's index key or carry non-string values that
    DynamoDB rejects with a 500. Raises ``ValueError`` (mapped to 400).
    """
    key = decode_cursor(token)
    if (
        not isinstance(key, dict)
        or not key
        or set(key) - set(_GSI1_CURSOR_KEYS)
        or not all(isinstance(v, str) for v in key.values())
        or key.get("GSI1PK") != f"TENANT#{tenant_id}"
        or not key.get("GSI1SK", "").startswith("MEMBER#")
    ):
        raise ValueError("Invalid pagination cursor")
    return key
