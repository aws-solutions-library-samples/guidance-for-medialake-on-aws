"""Collections table keys — pure functions, no AWS imports.

Every partition key starts with ``TENANT#{tenantId}`` (built on
:func:`shared_utilities.tenant_keys.tenant_pk`), so a row of one tenant can never
share a partition with a row of another. Nothing else in the domain concatenates a
key by hand. The row layout is ``openwiki/records/specs/collections-redesign/design.md``
(Data model); the index key attribute names are
``CollectionsService.GSI_KEYS`` in ``infra/constants/_services/collections.py``.
"""

from __future__ import annotations

from shared_utilities.tenant_keys import tenant_pk

CORE_SK = "META#CORE"
ITEM_SK_PREFIX = "ITEM#"
RULE_SK_PREFIX = "RULE#"
FAVORITE_SK_PREFIX = "FAVORITE#COLLECTION#"
GRANT_SK_PREFIX = "GRANT#"
#: Rows a purge keeps under the deleted root's partition (a cover waiting to be released).
#: Not core, item or rule rows, so the stream consumers do not see them.
PURGE_SK_PREFIX = "PURGE#"
PURGE_COVER_SK_PREFIX = "PURGE#COVER#"

#: Parent partition of a collection with no parent.
ROOT_PARENT = "ROOT"
#: Partition of the by-parent index that lists a tenant's collection types. The type
#: rows opt into by-parent, so the list needs no scan and no extra index.
TYPE_LIST_PARTITION = "COLLECTION_TYPES"
#: Partition of the by-parent index that lists every favorite of a tenant. Favorite rows opt in
#: like type rows do, so the erasure sweeper finds the per-user partitions with no scan and no
#: extra index. Nothing else reads this partition.
FAVORITE_LIST_PARTITION = "FAVORITES"
#: Partition and sort key of a tenant's erasure checkpoint row.
ERASURE_SK = "CHECKPOINT"

#: Attribute names of the four indexes (same values as ``CollectionsService.GSI_KEYS``).
PARENT_PK = "parentKey"
PARENT_SK = "nameKey"
OWNER_PK = "ownerKey"
GRANTEE_PK = "granteeKey"
REF_PK = "refLookupKey"
INDEX_COLLECTION_SK = "collectionKey"


def collection_pk(tenant_id: str, collection_id: str) -> str:
    """Partition of a collection's core, item and rule rows."""
    return f"{tenant_pk(tenant_id)}#COLLECTION#{collection_id}"


def collection_id_from_pk(pk: str) -> str:
    """The collection id of a ``collection_pk``. Raises ``ValueError`` on another shape."""
    marker = "#COLLECTION#"
    head, sep, tail = pk.partition(marker)
    if not sep or not tail or not head.startswith("TENANT#"):
        raise ValueError(f"not a collection partition key: {pk!r}")
    return tail


#: The kinds of partition this table holds besides a collection's own (core, item, rule rows).
#: None of them is a collection row, so the stream consumers pass them over.
_OTHER_PARTITION_KINDS = frozenset(
    {
        "USER",
        "COLLECTION_TYPE",
        "GRANTEE",
        "PARENT",
        "ERASURE",
        "OWNER",
        "FAVORITE",
        "REF",
    }
)


def is_other_partition(pk: str) -> bool:
    """Whether ``pk`` is a partition this service keeps that is not a collection's.

    Collection types, a user's favorites, grantee lookups and the like: rows the stream consumers
    have nothing to project or announce. A key of an unknown shape is not one of them.
    """
    head, _, rest = pk.partition("#")
    if head != "TENANT" or not rest:
        return False
    parts = rest.split("#", 2)
    return len(parts) >= 2 and parts[1] in _OTHER_PARTITION_KINDS


def user_pk(tenant_id: str, user_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#USER#{user_id}"


def type_pk(tenant_id: str, type_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#COLLECTION_TYPE#{type_id}"


def grantee_pk(tenant_id: str, grantee_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#GRANTEE#{grantee_id}"


def parent_key(tenant_id: str, parent_id: str | None) -> str:
    """by-parent partition: the children of ``parent_id`` (``None`` = root level)."""
    return f"{tenant_pk(tenant_id)}#PARENT#{parent_id or ROOT_PARENT}"


def type_list_key(tenant_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#PARENT#{TYPE_LIST_PARTITION}"


def favorite_list_key(tenant_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#PARENT#{FAVORITE_LIST_PARTITION}"


def erasure_pk(tenant_id: str) -> str:
    """Partition of the tenant's erasure checkpoint (the one row the sweeper writes)."""
    return f"{tenant_pk(tenant_id)}#ERASURE"


def name_key(name: str, entity_id: str) -> str:
    """by-parent sort key: case-insensitive name, then id so equal names page stably."""
    return f"{name.casefold()}#{entity_id}"


def owner_key(tenant_id: str, kind: str, owner_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#OWNER#{kind}#{owner_id}"


def item_sk(ref_key: str) -> str:
    return f"{ITEM_SK_PREFIX}{ref_key}"


def rule_sk(rule_id: str) -> str:
    return f"{RULE_SK_PREFIX}{rule_id}"


def favorite_sk(collection_id: str) -> str:
    return f"{FAVORITE_SK_PREFIX}{collection_id}"


def favorite_lookup_key(tenant_id: str, collection_id: str) -> str:
    """by-ref partition of the favorites of one collection (sort key: the user id).

    Favorite rows opt into the by-ref index with this key so a purge finds every user's
    favorite of a collection with one query and no new index. The partition never collides
    with an item's (``#REF#``).
    """
    return f"{tenant_pk(tenant_id)}#FAVORITE#COLLECTION#{collection_id}"


def grant_sk(collection_id: str) -> str:
    return f"{GRANT_SK_PREFIX}{collection_id}"


def owning_ref(ref_key: str) -> str:
    """The thing a reference points into: the asset for an asset or a segment of it, or the entity.

    ``ASSET#a`` and ``ASEG#a#...`` both give ``ASSET#a`` so one by-ref partition holds every
    item an asset owns. Raises ``ValueError`` for an unknown ref key.
    """
    head, _, rest = ref_key.partition("#")
    if not rest:
        raise ValueError(f"not a ref key: {ref_key!r}")
    if head == "ASSET":
        return ref_key
    if head == "ASEG":
        return f"ASSET#{rest.split('#', 1)[0]}"
    if head == "ENTITY":
        return ref_key
    raise ValueError(f"unknown ref key kind: {ref_key!r}")


def owning_id(ref_key: str) -> str:
    """The bare asset or entity id a reference points into (``ASEG#a#...`` gives ``a``)."""
    return owning_ref(ref_key).partition("#")[2]


def ref_lookup_key(tenant_id: str, ref_key: str) -> str:
    """by-ref partition for a ref key's owner (see :func:`owning_ref`)."""
    return f"{tenant_pk(tenant_id)}#REF#{owning_ref(ref_key)}"


def ref_lookup_sort(collection_id: str, ref_key: str) -> str:
    """by-ref sort key: unique per item row, grouped by collection."""
    return f"{collection_id}#{ref_key}"


def split_ref_lookup_sort(value: str) -> tuple[str, str]:
    """Inverse of :func:`ref_lookup_sort`. Raises ``ValueError`` on another shape."""
    collection_id, sep, ref_key = value.partition("#")
    if not sep or not collection_id or not ref_key:
        raise ValueError(f"not a by-ref sort key: {value!r}")
    return collection_id, ref_key
