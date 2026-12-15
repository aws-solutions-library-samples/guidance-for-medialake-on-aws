"""Reader for Auth's ``authz-projection`` table: a collection's row and its path.

The canonical source. The custom authorizer is bundled with ``Code.from_asset()`` and
cannot import this layer, so ``backend/src/auth/custom_authorizer/projection_reader.py``
is a byte-identical copy. ``backend/tests/guardrails/test_collection_access_copy_in_sync.py``
fails on any drift. The WebSocket subscribe check and the access-drop worker import this
copy from the layer.

What it does, and nothing more:

1. One consistent ``GetItem`` for the collection's resource row. The tenant comes from the
   caller's token, so the key can never name another tenant's row.
2. One ``BatchGetItem`` over the row's ``path`` (ancestors, root first), in chunks of 100
   keys, retrying unprocessed keys a bounded number of times.
3. Rows in the order :func:`shared_utilities.collection_access.effective_access` takes:
   the collection first, then its ancestors, nearest first, reshaped to that module's row
   shape.

A missing row, on the collection or on any ancestor, means *not found*: the reader returns
``None``. Any storage error, and rows that cannot be trusted, raise
:class:`ProjectionUnavailable`; callers fail closed on both.

One exception, for collections that were just created. A row reaches the projection through
an event, about a second later (12.7 s at worst), so a caller that passes ``collections_table``
gets a fallback for any row on the path (the collection or an ancestor) the projection does
not have yet: one strongly consistent ``GetItem`` per missing row on the Collections table
(``GetItem`` only), mapped to the projection's row shape, then the same decision over all the
rows. At most ``MAX_FALLBACK_ROWS`` (5) rows per decision; more is *not found*. The result
carries ``from_fallback=True`` and callers must not cache a decision made from it. A tenant
with a ``TENANT_ERASED`` marker in the projection gets no fallback. A row that is missing or
deleted in the Collections table too is *not found*.

The module has no AWS imports. The caller passes a boto3 ``dynamodb`` *resource* (it owns
the timeout, retry configuration and circuit breaker), so it runs under moto in a test and
under the authorizer's bounded client in production.

Row shape (written by ``auth/workers/collection_access``)::

    PK=RESOURCE#{tenant}#Collection#{id}, SK=ROW, tenant_id, resource_id, version,
    path_version, status, owner_kind, owner_id, parent_id, path, inherit,
    grants {users|teams|tenant: {grantee: {level, expires_at?}}}
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

__all__ = [
    "BATCH_GET_LIMIT",
    "COLLECTION",
    "COLLECTIONS_CORE_SK",
    "MAX_FALLBACK_ROWS",
    "CollectionPath",
    "ProjectionUnavailable",
    "read_ancestors",
    "read_collection_path",
    "resource_key",
    "to_access_row",
]

COLLECTION = "Collection"
ROW_SK = "ROW"

#: The erasure marker of a tenant, ``TENANT_ERASED#{tenant}`` / ``MARKER``, in the projection
#: table. Written by the erasure worker (``workers/tenant_erasure/projection_erasure.py``).
ERASED_MARKER_PK_PREFIX = "TENANT_ERASED#"
ERASED_MARKER_SK = "MARKER"

#: Collections table core row: ``PK=TENANT#{tenant}#COLLECTION#{id}``, ``SK=META#CORE``
#: (``collections/domain/keys.py``; repeated here because this reader cannot import it).
COLLECTIONS_CORE_SK = "META#CORE"
_STATUS_ACTIVE = "active"

#: Most rows on one path (the collection and its ancestors) a decision may read from the
#: Collections table because the projection has none yet. More than this is *not found*.
MAX_FALLBACK_ROWS = 5

#: ``BatchGetItem`` accepts at most 100 keys per call.
BATCH_GET_LIMIT = 100

#: Rounds of re-sending ``UnprocessedKeys`` before the read fails closed.
MAX_UNPROCESSED_ROUNDS = 4
_BACKOFF_SECONDS = 0.025

#: Only the attributes the decision needs. ``status`` and ``path`` are DynamoDB reserved
#: words, so every name goes through an alias.
_PROJECTED = (
    "resource_id",
    "tenant_id",
    "version",
    "path_version",
    "status",
    "owner_kind",
    "owner_id",
    "parent_id",
    "path",
    "inherit",
    "grants",
    "path_rewrite_blocked",
)
_NAMES = {f"#a{i}": name for i, name in enumerate(_PROJECTED)}
_PROJECTION = ", ".join(_NAMES)


class ProjectionUnavailable(RuntimeError):  # noqa: N818 - reads as a state, not an error class
    """The projection could not be read, or holds a row that cannot be trusted."""


def resource_key(tenant_id: str, resource_id: str) -> str:
    """The partition key of one ``Collection`` row: ``RESOURCE#{tenant}#Collection#{id}``."""
    return f"RESOURCE#{tenant_id}#{COLLECTION}#{resource_id}"


def _clean_id(value: Any) -> bool:
    # ``#`` is the key separator; an id that carries one could alias another key.
    return isinstance(value, str) and bool(value) and "#" not in value


def _key(tenant_id: str, resource_id: str) -> dict[str, str]:
    return {"PK": resource_key(tenant_id, resource_id), "SK": ROW_SK}


@dataclass(frozen=True)
class CollectionPath:
    """A collection's rows, ready for ``effective_access``.

    ``rows`` is the collection first, then each ancestor nearest first, in the access
    module's row shape. ``versions`` is ``(id, version, path_version)`` for each of them in
    the same order; :attr:`fingerprint` hashes it for the decision-cache key.
    """

    rows: list[dict[str, Any]]
    versions: tuple[tuple[str, int, int], ...]
    #: ``True`` when the collection's own row came from the Collections table because the
    #: projection had none yet. Such a decision is never cached.
    from_fallback: bool = False

    @property
    def fingerprint(self) -> str:
        """``sha1("{id}@{version}.{pathVersion};" for every row)[:16]``.

        Any grant, owner, parent or status change bumps ``version`` and any move bumps
        ``path_version``, so the key changes with every fact a decision used.
        """
        text = "".join(f"{rid}@{version}.{pv};" for rid, version, pv in self.versions)
        return hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def _integer(item: dict[str, Any], field: str) -> int:
    value = item.get(field)
    # DynamoDB hands numbers back as Decimal; bool is an int subclass and is not a version.
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ProjectionUnavailable(f"row has no usable {field}")
    return int(value)


def _grant_map(raw: Any) -> dict[str, dict[str, str]]:
    """``{grantee: {level, expires_at?}}`` -> ``{grantee: {level, expiresAt?}}``."""
    out: dict[str, dict[str, str]] = {}
    if not isinstance(raw, dict):
        return out
    for grantee, grant in raw.items():
        if not isinstance(grantee, str) or not isinstance(grant, dict):
            continue
        entry = {"level": grant.get("level")}
        expires = grant.get("expires_at", grant.get("expiresAt"))
        if expires is not None:
            entry["expiresAt"] = expires
        out[grantee] = entry
    return out


def _tenant_grant(raw: Any, tenant_id: str) -> dict[str, str]:
    """The tenant-wide grant, in the access module's flat shape ``{level, expiresAt?}``.

    The event keys it by grantee like the other two sets. The one belonging to the caller's
    tenant counts; a flat grant is accepted as is. Anything else is ignored (fail closed).
    """
    if not isinstance(raw, dict) or not raw:
        return {}
    if "level" in raw:
        flat = _grant_map({tenant_id: raw})
        return flat.get(tenant_id, {})
    return _grant_map(raw).get(tenant_id, {})


def to_access_row(item: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    """Reshape a stored row into the access module's row shape."""
    grants = item.get("grants") if isinstance(item.get("grants"), dict) else {}
    owner_kind, owner_id = item.get("owner_kind"), item.get("owner_id")
    return {
        "id": item.get("resource_id"),
        "tenant_id": item.get("tenant_id"),
        "status": item.get("status"),
        "owner": {"kind": owner_kind, "id": owner_id if isinstance(owner_id, str) else ""},
        "parent_id": item.get("parent_id") or None,
        "inherit": item.get("inherit") is True,
        "path_rewrite_blocked": item.get("path_rewrite_blocked") is True,
        "grants": {
            "users": _grant_map(grants.get("users")),
            "teams": _grant_map(grants.get("teams")),
            "tenant": _tenant_grant(grants.get("tenant"), tenant_id),
        },
    }


def _get_row(dynamodb: Any, table_name: str, tenant_id: str, resource_id: str) -> Any:
    response = dynamodb.Table(table_name).get_item(
        Key=_key(tenant_id, resource_id),
        ConsistentRead=True,
        ProjectionExpression=_PROJECTION,
        ExpressionAttributeNames=_NAMES,
    )
    return response.get("Item")


def _is_erased(dynamodb: Any, table_name: str, tenant_id: str) -> bool:
    response = dynamodb.Table(table_name).get_item(
        Key={"PK": f"{ERASED_MARKER_PK_PREFIX}{tenant_id}", "SK": ERASED_MARKER_SK},
        ConsistentRead=True,
        ProjectionExpression="PK",
    )
    return bool(response.get("Item"))


#: The Collections core row attributes the fallback maps. ``status``, ``path`` and ``owner``
#: are DynamoDB reserved words, so every name goes through an alias.
_CORE_FIELDS = (
    "tenant_id",
    "collection_id",
    "version",
    "path_version",
    "status",
    "owner",
    "parent_id",
    "path",
    "inherit",
    "grants",
    "path_rewrite_blocked",
)
_CORE_NAMES = {f"#c{i}": name for i, name in enumerate(_CORE_FIELDS)}
_CORE_PROJECTION = ", ".join(_CORE_NAMES)


def _fallback_rows(
    dynamodb: Any,
    table_name: str,
    collections_table: str,
    tenant_id: str,
    collection_ids: list[str],
) -> dict[str, dict[str, Any]] | None:
    """Rows from the Collections table, in the projection's stored shape, keyed by id.

    ``None`` (not found) for a tenant with an erasure marker, and when any of the rows is
    missing or not active. One strongly consistent ``GetItem`` per id on the Collections
    table (never a batch, query or scan); the erasure marker is read first, from the projection.
    """
    out: dict[str, dict[str, Any]] = {}
    try:
        if _is_erased(dynamodb, table_name, tenant_id):
            return None
        for collection_id in collection_ids:
            response = dynamodb.Table(collections_table).get_item(
                Key={
                    "PK": f"TENANT#{tenant_id}#COLLECTION#{collection_id}",
                    "SK": COLLECTIONS_CORE_SK,
                },
                ConsistentRead=True,
                ProjectionExpression=_CORE_PROJECTION,
                ExpressionAttributeNames=_CORE_NAMES,
            )
            item = response.get("Item")
            if not item or item.get("status") != _STATUS_ACTIVE:
                return None
            # The core row of another tenant or another collection cannot be the one asked for.
            if item.get("tenant_id") != tenant_id or item.get("collection_id") != collection_id:
                raise ProjectionUnavailable("collections row does not match the key")
            out[collection_id] = _core_to_projection(item, tenant_id, collection_id)
    except ProjectionUnavailable:
        raise
    except Exception as exc:
        raise ProjectionUnavailable(f"collections read failed: {type(exc).__name__}") from exc
    return out


def _core_to_projection(item: dict[str, Any], tenant_id: str, collection_id: str) -> dict[str, Any]:
    owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
    grants = item.get("grants") if isinstance(item.get("grants"), dict) else {}
    return {
        "resource_id": collection_id,
        "tenant_id": tenant_id,
        "version": item.get("version"),
        "path_version": item.get("path_version", 0),
        "status": item.get("status"),
        "owner_kind": owner.get("kind"),
        "owner_id": owner.get("id"),
        "parent_id": item.get("parent_id"),
        "path": item.get("path", []),
        "inherit": item.get("inherit", True),
        "grants": grants,
        "path_rewrite_blocked": item.get("path_rewrite_blocked"),
    }


def _batch_get_rows(
    dynamodb: Any,
    table_name: str,
    tenant_id: str,
    resource_ids: Iterable[str],
    sleep: Callable[[float], None],
) -> dict[str, dict[str, Any]]:
    """Rows by id, for ids that exist. Chunks of 100; unprocessed keys retried, bounded."""
    ids = list(resource_ids)
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), BATCH_GET_LIMIT):
        request: dict[str, Any] | None = {
            table_name: {
                "Keys": [_key(tenant_id, rid) for rid in ids[start : start + BATCH_GET_LIMIT]],
                "ConsistentRead": True,
                "ProjectionExpression": _PROJECTION,
                "ExpressionAttributeNames": _NAMES,
            }
        }
        for attempt in range(MAX_UNPROCESSED_ROUNDS + 1):
            response = dynamodb.batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(table_name, []):
                rid = item.get("resource_id")
                if isinstance(rid, str):
                    found[rid] = item
            request = response.get("UnprocessedKeys") or None
            if not request:
                break
            if attempt == MAX_UNPROCESSED_ROUNDS:
                raise ProjectionUnavailable("projection read left keys unprocessed")
            sleep(_BACKOFF_SECONDS * (2**attempt))
    return found


def read_ancestors(
    dynamodb: Any,
    table_name: str,
    tenant_id: str,
    path: list[str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    collections_table: str | None = None,
    fallback_budget: int = MAX_FALLBACK_ROWS,
) -> CollectionPath | None:
    """The rows of ``path`` (ancestor ids, root first), nearest first; ``None`` if any is missing.

    With ``collections_table`` set, an ancestor with no projection row is read from the
    Collections table instead, at most ``fallback_budget`` of them (more is *not found*).

    One ``BatchGetItem`` per 100 keys. The result holds the ancestors only; the caller
    puts the collection's own row in front of it. Used directly by the access-drop worker,
    which holds the collection's facts in the event and needs only its ancestors.
    """
    if not _clean_id(tenant_id) or not isinstance(path, list) or not all(map(_clean_id, path)):
        raise ProjectionUnavailable("row has a malformed path")
    # Root first on the wire; the access module wants nearest first. A path that repeats
    # an id is a cycle and cannot be read.
    ancestors = list(reversed(path))
    if len(set(ancestors)) != len(ancestors):
        raise ProjectionUnavailable("row has a cyclic path")
    if not ancestors:
        return CollectionPath(rows=[], versions=())
    try:
        by_id = _batch_get_rows(dynamodb, table_name, tenant_id, ancestors, sleep)
    except ProjectionUnavailable:
        raise
    except Exception as exc:
        raise ProjectionUnavailable(f"projection read failed: {type(exc).__name__}") from exc
    missing = [ancestor_id for ancestor_id in ancestors if ancestor_id not in by_id]
    if missing:
        if not collections_table or len(missing) > fallback_budget:
            return None
        by_id.update(
            _fallback_rows(dynamodb, table_name, collections_table, tenant_id, missing) or {}
        )
        if any(ancestor_id not in by_id for ancestor_id in ancestors):
            return None
    items = [by_id[ancestor_id] for ancestor_id in ancestors]
    collected = _collect(items, tenant_id)
    # A descendant of a moved collection keeps its old path until the path rewrite reaches it,
    # and until then the old ancestors decide. An ancestor's stored parent is its new parent,
    # so each ancestor is linked to the next row of the path (the last has no parent): the
    # chain follows the path the row stores, never a parent it has not been rewritten to.
    for index, row in enumerate(collected.rows):
        row["parent_id"] = collected.rows[index + 1]["id"] if index + 1 < len(items) else None
    collected = replace(collected, from_fallback=bool(missing))
    return collected


def _collect(items: list[dict[str, Any]], tenant_id: str) -> CollectionPath:
    rows: list[dict[str, Any]] = []
    versions: list[tuple[str, int, int]] = []
    for item in items:
        if item.get("tenant_id") != tenant_id or not _clean_id(item.get("resource_id")):
            raise ProjectionUnavailable("row does not belong to the caller's tenant")
        rows.append(to_access_row(item, tenant_id))
        versions.append(
            (str(item["resource_id"]), _integer(item, "version"), _integer(item, "path_version"))
        )
    return CollectionPath(rows=rows, versions=tuple(versions))


def read_collection_path(
    dynamodb: Any,
    table_name: str,
    tenant_id: str,
    collection_id: str,
    *,
    collections_table: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> CollectionPath | None:
    """The collection's row and its ancestors' rows, or ``None`` when any is missing.

    ``tenant_id`` must come from the verified token. ``None`` means *not found*: the
    collection, or an ancestor on its path, has no row (a path with a gap cannot be
    evaluated). With ``collections_table`` set, a missing row for the collection itself is
    first looked up in the Collections table (see the module docs). Raises
    :class:`ProjectionUnavailable` on a storage error that outlives the bounded retry, and on a
    row that does not carry the fields a decision needs.
    """
    if not _clean_id(tenant_id) or not _clean_id(collection_id):
        return None
    try:
        head = _get_row(dynamodb, table_name, tenant_id, collection_id)
    except Exception as exc:
        raise ProjectionUnavailable(f"projection read failed: {type(exc).__name__}") from exc
    from_fallback = False
    if not head:
        if not collections_table:
            return None
        found = _fallback_rows(dynamodb, table_name, collections_table, tenant_id, [collection_id])
        if found is None:
            return None
        head = found[collection_id]
        from_fallback = True
    path = head.get("path")
    if not isinstance(path, list) or collection_id in path:
        raise ProjectionUnavailable("row has a malformed or cyclic path")
    ancestors = read_ancestors(
        dynamodb,
        table_name,
        tenant_id,
        path,
        sleep=sleep,
        collections_table=collections_table,
        fallback_budget=MAX_FALLBACK_ROWS - int(from_fallback),
    )
    if ancestors is None:
        return None
    from_fallback = from_fallback or ancestors.from_fallback
    own = _collect([head], tenant_id)
    return CollectionPath(
        rows=own.rows + ancestors.rows,
        versions=own.versions + ancestors.versions,
        from_fallback=from_fallback,
    )
