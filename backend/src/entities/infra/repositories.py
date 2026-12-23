"""DynamoDB repository for canonical entity records.

Two tables, keys from
:mod:`shared_utilities.entity_keys`:

* ``entities-data`` — one partition per entity, ``PK = TENANT#{t}#ENTITY#{e}``:
  ``CORE`` (identity and lifecycle), ``META#{ns}#V#{n}`` / ``META#{ns}#ALIAS``
  (versioned metadata) and ``REL#{relationshipId}`` (this entity's copy of each
  link). An asset's side of an asset-to-entity link lives in the asset partition
  ``TENANT#{t}#ASSET#{a}``. Purging an entity is a query on one partition.
* ``entities-control`` — tenant-lifetime records with the tenant-rooted
  ``PK = TENANT#{t}`` layout: the entity-type and relationship-type catalogs,
  display-sweep watermarks, schema pointers, the asset predicate projection and
  workflow projections.

Product browse and counts are OpenSearch's job; this module never lists a
tenant's entities. Maintenance enumeration uses the sparse ``GSI_ENTITY_ENUM``.

Relationship rows carry no counters on ``CORE``: a link writes one row in each
endpoint partition, a lifecycle check on each entity endpoint and Activity, and
no counter, so a link never contends with a rename on the entity row.

Every write goes through ``infra.entity_writes.EntityWrite``: one transaction per
operation, holding the change, a ``CORE#V#`` snapshot when ``CORE`` changes, and an
Activity row per affected entity.

"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain.activity import ROLE_MIRROR, ROLE_PRIMARY, ActivityContext, changed_fields
from domain.metadata_write import ANY_ALIAS, NO_LATEST, MetadataWrite
from domain.primary_asset import primary_is_human_chosen
from domain.relationship_identity import relationship_id_for
from domain.write_errors import (
    ENTITY_MERGED,
    ENTITY_PURGING,
    ENTITY_TOO_LARGE,
    ENTITY_TRASHED,
    NOT_FOUND,
    NOT_IN_TRASH,
    VERSION_CONFLICT,
    ConditionFailed,
    EntityWriteError,
)
from infra.entity_writes import (
    ANY,
    DELETED,
    LIVE,
    MAX_METADATA_NAMESPACES,
    NOT_PURGING,
    REMOVABLE,
    EntityWrite,
    ensure_metadata_fits,
)
from infra.identity_keys import SYSTEM_TENANTS_PK, TENANTLIFECYCLE

from shared_utilities import entity_keys as ek
from shared_utilities.block_versions import newest_live_major
from shared_utilities.collection_membership import ITEMS_ATTRIBUTE, collection_ids_of
from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.entity_redirects import follow_redirects
from shared_utilities.exceptions import ConflictError, RateLimitedError

logger = Logger(child=True)


def _sortable_stamp(value: str) -> str | None:
    """A fixed-width UTC ISO stamp, so lexicographic order IS chronological order.

    The entity-type projection's monotonic guard is a DynamoDB string comparison
    (``source_updated_at <= :incoming``), and the producers build their stamps with
    ``utc_iso()`` — ``datetime.isoformat()``, which OMITS the ``.ffffff`` component
    when ``microsecond == 0``. Since ``.`` (0x2E) sorts before ``Z`` (0x5A), a
    whole-second stamp compares as LATER than a sub-second stamp in the same second,
    and the guard inverts in both directions:

    * stored ``…04.500000Z`` vs incoming ``…04Z`` (genuinely older) — the condition
      passes, so an older event overwrites a newer projection;
    * stored ``…04Z`` vs incoming ``…04.900000Z`` (genuinely newer) — the condition
      fails, so a legitimate newer projection is silently refused as stale. That is
      the worse direction, because the guard exists to prevent exactly that outcome.

    Roughly a one-in-a-million window per event, which is precisely the kind of thing
    that never shows up in a test written against hand-picked timestamps. Normalising
    here rather than at each producer keeps ONE definition of the ordering key, on the
    only code that stores and compares it.

    An unparseable value yields ``None`` — "this event carries no usable ordering fact" —
    and it must NOT be stored. A malformed stamp must not raise inside a projection
    worker, but persisting it is worse than raising: the guard is
    ``source_updated_at <= :incoming``, and one stored ``"garbage"`` compares GREATER than
    every ISO stamp that follows it (``g`` 0x67 > ``2`` 0x32), so the condition fails for
    every later legitimate write. A single malformed producer stamp would wedge that one
    type's projection permanently and silently — the exact staleness the guard exists to
    prevent, made unrecoverable. Callers write the row without the attribute instead,
    which leaves the next well-formed event to re-establish ordering via ``not_exists()``.

    A row written before this normalisation may hold a whole-second stamp; the first
    normalised write replaces it, and this projection is rebuilt by any subsequent event
    for the type.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


# Control-table catalog rows. Every prefix below is disjoint from the others in
# the tenant partition, so each catalog query returns its own rows only.
# Entity-type projection rows:
_ENTITY_TYPE_SK_PREFIX = "ENTITYTYPE#"


def resolvable_major_of(major_statuses: dict[str, Any] | None) -> int | None:
    """The major new writes validate against: highest ``active``, else highest ``deprecated``.

    The Schema service's own rule (``shared_utilities.block_versions``), applied to the
    statuses the version-level lifecycle events projected onto the type row. A minor or patch
    publish leaves its major ``active``; only deprecate and archive change a major's status.
    """
    statuses = [(int(m), str(s)) for m, s in (major_statuses or {}).items() if str(m).isdigit()]
    return newest_live_major(statuses)


# The read plane's display-sweep watermark, on its OWN item rather than an attribute of
# the ENTITYTYPE# row. It cannot live on that row: `upsert_entity_type` writes it with a
# wholesale `put_item` — deliberately, so clearing a pointer in the source schema clears
# it here — which REPLACES the item and silently deleted any attribute the catalog worker
# does not itself carry. Verified against a real deployment: one icon-only PATCH wiped the
# watermark the read plane had just written. A distinct item makes the ownership physical
# instead of a convention two workers have to keep.
#
# Deliberately NOT prefixed `ENTITYTYPE` + suffix: `begins_with(SK, "ENTITYTYPE#")` would
# not match `ENTITYTYPESWEEP#...` today, but the difference is one character in a listing
# query, and near-miss prefixes have caused listing bugs here before.
_TYPE_DISPLAY_SK_PREFIX = "TYPEDISPLAY#"

# Relationship-type projection rows (``begins_with("ENTITYTYPE#")`` does not match
# ``RELTYPE#...``).
_RELATIONSHIP_TYPE_SK_PREFIX = "RELTYPE#"

#: One row per (location, narrative-location) pair the depiction derivation manages
#: (``workers/derive_depictions``): which derived ``depicts`` edge currently stands for the
#: pair and what it carries. It is the reconciler's memory: the edge ids are derived from
#: dates, so without it a moved shoot day could not find the edge it must retire.
_DEPICTION_PAIR_SK_PREFIX = "DEPICTPAIR#"

# Reserved tenant partition for platform-owned ("system") entity types. The
# Schema Service seeds + publishes system types (currently just ``person``)
# under this tenant id; the projection worker writes them to PK=TENANT#SYSTEM,
# and GET /entities/types merges this partition into every tenant's catalog.
SYSTEM_TENANT_ID = "SYSTEM"


def entity_type_partition_order(tenant_id: str) -> tuple[str, ...]:
    """The catalog partitions a tenant's type lookup consults, in precedence order.

    Tenant partition first, shared ``SYSTEM`` partition second — so on a slug
    collision a tenant-authored type SHADOWS the platform-owned one, and the
    SYSTEM partition is consulted exactly once when the tenant IS ``SYSTEM``.

    This is THE single spelling of that precedence rule. It used to live as
    three identical inline expressions (:meth:`EntityRepository.get_entity_type_by_slug`,
    the read-time thumbnail resolver's ``_thumbnail_field_by_slug``, and the
    entity indexer's ``_thumbnail_field_for``) — three copies of a rule that
    silently diverges the browse, search, and projection answers for the same
    entity if any one drifts.
    """
    return (tenant_id,) if tenant_id == SYSTEM_TENANT_ID else (tenant_id, SYSTEM_TENANT_ID)


_dynamodb_resource: Any = None
_dynamodb_client: Any = None


class MergeTargetMergedError(RuntimeError):
    """The merge survivor was itself merged before the write committed."""

    def __init__(self, survivor_id: str) -> None:
        super().__init__(
            f"Merge target '{survivor_id}' was merged by a concurrent request; "
            "merge into its surviving identity instead"
        )
        self.survivor_id = survivor_id


class EndpointMissingError(RuntimeError):
    """A relationship write named an entity endpoint that does not exist."""

    def __init__(self, entity_id: str) -> None:
        super().__init__(f"entity '{entity_id}' does not exist")
        self.entity_id = entity_id


#: The ``source_type``/``target_type`` value marking an endpoint that is an asset
#: rather than an entity. Its copy of a link lives in the asset partition.
_ASSET_ENDPOINT_TYPE = "asset"

#: The largest page of an entity's relationships one call returns.
RELATIONSHIP_PAGE_MAX = 500
#: DynamoDB query pages (1 MB each) one relationships page may read before it stops and
#: returns a cursor. Bounds a filtered read of a high-degree entity whatever it matches.
_RELATIONSHIP_PAGE_QUERIES = 4


def _survivor_link_id(tenant_id: str, row: dict[str, Any]) -> str:
    """The id *row*'s link has between its resolved endpoints; ``""`` when it has none."""
    try:
        return relationship_id_for(
            tenant_id=tenant_id,
            relationship_type=str(row.get("relationship_type") or ""),
            source_id=str(row.get("source_id") or ""),
            target_id=str(row.get("target_id") or ""),
            metadata=row.get("metadata") if isinstance(row.get("metadata"), dict) else None,
        )
    except ValueError:
        return ""


#: Control partition listing every tenant that has used Trash (the sweeper's visit list).
TRASH_TENANTS_PK = "SYSTEM#TRASH-TENANTS"

#: Days an entity stays in Trash, from deploy config ``entities.trash.retention_days``.
_TRASH_RETENTION_ENV = "ENTITY_TRASH_RETENTION_DAYS"


def trash_retention_days() -> int:
    import os

    try:
        return max(1, int(os.environ.get(_TRASH_RETENTION_ENV) or 30))
    except ValueError:
        return 30


def _iso_after_days(start: str, days: int) -> str:
    """*start* (an Activity timestamp) plus *days*, in the same fixed-width form."""
    from datetime import timedelta

    moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return (moment + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


#: Index attributes on entity rows that are storage detail, never API data.
#: ``GSI_ENTITY_ENUM`` sort-key prefix (see ``entity_keys.enum_keys``).
_ENUM_SK_PREFIX = ek.enum_keys("t", "e")["ENUM_SK"].removesuffix("e")

_INDEX_ATTRIBUTES = frozenset(attr for _, pk, sk in ek.DATA_INDEXES for attr in (pk, sk))

_serializer = TypeSerializer()


def _to_decimal(value: Any) -> Any:
    """Recursively convert floats → Decimal (DynamoDB rejects bare floats).

    Booleans are ``int`` subclasses but **not** ``float``, so they pass through
    unchanged (serialized as BOOL).
    """
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_to_decimal(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_decimal(v) for k, v in value.items()}
    return value


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    """Marshal a plain dict into DynamoDB low-level (transact) attribute values."""
    return {k: _serializer.serialize(v) for k, v in _to_decimal(item).items()}


def _strip(item: dict[str, Any]) -> dict[str, Any]:
    """Remove table and index keys from a stored row."""
    return strip_dynamo_keys(item, extra_keys=_INDEX_ATTRIBUTES)


def _resource() -> Any:
    global _dynamodb_resource  # noqa: PLW0603
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource


def _table() -> Any:
    """The ``entities-data`` table."""
    return _resource().Table(ek.data_table_name())


def _control() -> Any:
    """The ``entities-control`` table."""
    return _resource().Table(ek.control_table_name())


def _client() -> Any:
    """Return a cached **low-level** DynamoDB client for hand-marshalled calls.

    ``TransactWriteItems`` here is built with values already serialized into
    low-level attribute-value form (via ``_marshal``). It must therefore go through
    a *plain* ``boto3.client`` — NOT ``resource.meta.client``, whose high-level
    type-transform handler would serialize them a second time.
    """
    global _dynamodb_client  # noqa: PLW0603
    if _dynamodb_client is None:
        _dynamodb_client = boto3.client("dynamodb")
    return _dynamodb_client


def _encode_cursor(last_key: dict[str, Any] | None) -> str | None:
    """Encode a DynamoDB ``LastEvaluatedKey`` (or any small dict) as an opaque cursor."""
    if not last_key:
        return None
    return base64.urlsafe_b64encode(json.dumps(last_key, default=str).encode()).decode()


def _decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    """Decode an opaque cursor back into a dict, or ``None`` if absent or malformed."""
    if not cursor:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _query_all(table: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Every row a query matches, following ``LastEvaluatedKey``."""
    items: list[dict[str, Any]] = []
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


#: A caller-supplied builder for an operation's domain events. It receives the
#: state the operation is about to commit (the new ``CORE``, or the link) and
#: returns one event, a list, or ``None``. The events are committed on the
#: primary Activity row and published by the relay, never from the request path.
EventsFor = Callable[[dict[str, Any]], Any]


def _events(event_for: EventsFor | None, state: dict[str, Any]) -> list[Any] | None:
    if event_for is None:
        return None
    built = event_for(state)
    if built is None:
        return None
    return list(built) if isinstance(built, (list, tuple)) else [built]


def _core_key(tenant_id: str, entity_id: str) -> dict[str, str]:
    return {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.CORE}


def _endpoint_pk(tenant_id: str, endpoint_id: str, endpoint_type: str) -> str:
    """The partition holding one endpoint's copy of a link."""
    if endpoint_type == _ASSET_ENDPOINT_TYPE:
        return ek.asset_pk(tenant_id, endpoint_id)
    return ek.entity_pk(tenant_id, endpoint_id)


def _cancellation_codes(exc: ClientError) -> list[str]:
    return [str(r.get("Code") or "") for r in exc.response.get("CancellationReasons") or []]


class EntityRepository:
    """Reads and writes canonical entity records in the entity tables."""

    # -----------------------------------------------------------------
    # CORE
    #
    # Every write goes through ``infra.entity_writes.EntityWrite``: one transaction
    # holding the change, a ``CORE#V#`` snapshot when ``CORE`` changes, and an
    # Activity row per affected entity. ``ctx`` names who is writing; there is no
    # write without one.
    # -----------------------------------------------------------------

    #: Re-reads allowed when a write without an ``expected_version`` loses a race.
    _UPDATE_ATTEMPTS = 3

    def next_doc_seq(self, tenant_id: str, entity_id: str) -> int:
        """Atomically allocate the entity's next search projection sequence.

        Every (re)index allocates one BEFORE it reads the CORE row, and writes the
        document with that value as its OpenSearch external version, so a rebuild that
        read older state can never overwrite a newer one.
        """
        resp = _table().update_item(
            Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.SEQ},
            UpdateExpression="SET #s = if_not_exists(#s, :zero) + :one",
            ExpressionAttributeNames={"#s": "doc_seq"},
            ExpressionAttributeValues={":zero": 0, ":one": 1},
            ReturnValues="UPDATED_NEW",
        )
        return int(resp["Attributes"]["doc_seq"])

    def discard_doc_seq(self, tenant_id: str, entity_id: str) -> None:
        """Delete the entity's SEQ row, whatever it holds.

        For an index event that names an entity with no ``CORE`` row (purged or erased):
        the allocation made for it would otherwise leave a SEQ row with nothing to order.
        Overlapping events leave the counter past 1, so the value is not a test.
        """
        _table().delete_item(Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.SEQ})

    def tenant_erasing(self, tenant_id: str) -> bool:
        """Whether the tenant is deleted or being erased (one consistent GetItem).

        Reads the tenant lifecycle row the entities erasure worker flips to ``deleted``
        before it removes anything (``TenantDeletionRequested``). The row stays after the
        erasure, so the answer holds for a late event too.
        """
        item = (
            _control()
            .get_item(
                Key={"PK": SYSTEM_TENANTS_PK, "SK": f"{TENANTLIFECYCLE}{tenant_id}"},
                ConsistentRead=True,
            )
            .get("Item")
        )
        return bool(item) and item.get("status") == "deleted"

    def current_doc_seq(self, tenant_id: str, entity_id: str) -> int | None:
        """The entity's last allocated search sequence, or None before the first index.

        A read, never an allocation: a delete announced after a purge must not recreate
        the SEQ row the purge removed.
        """
        item = (
            _table()
            .get_item(
                Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.SEQ}, ConsistentRead=True
            )
            .get("Item")
        )
        return int(item["doc_seq"]) if item and item.get("doc_seq") is not None else None

    def apply_collection_item(
        self, tenant_id: str, entity_id: str, key: str, entry: dict[str, Any]
    ) -> bool:
        """Record one collection item on the entity's ``COLLECTIONS`` row (last-writer-wins).

        ``entry`` is ``{"c": collection_id, "v": itemVersion, "p": present}`` under ``key``
        (``shared_utilities.collection_membership``). It is written only when the entity has
        no entry for ``key`` yet or the stored version is lower, so a redelivered or
        out-of-order event changes nothing. Returns whether the row changed. An entity whose
        ``CORE`` is gone gets no row (a purged entity keeps nothing); a purge that lands
        between the check and the write leaves one orphan row, which the next purge pass
        removes with the rest of the partition.
        """
        if (
            _table()
            .get_item(Key=_core_key(tenant_id, entity_id), ProjectionExpression="PK")
            .get("Item")
            is None
        ):
            return False
        row_key = {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.COLLECTIONS}
        _table().update_item(
            Key=row_key,
            UpdateExpression="SET #ci = if_not_exists(#ci, :empty), tenant_id = :t",
            ExpressionAttributeNames={"#ci": ITEMS_ATTRIBUTE},
            ExpressionAttributeValues={":empty": {}, ":t": tenant_id},
        )
        try:
            _table().update_item(
                Key=row_key,
                UpdateExpression="SET #ci.#k = :e",
                ConditionExpression="attribute_not_exists(#ci.#k) OR #ci.#k.#v < :v",
                ExpressionAttributeNames={"#ci": ITEMS_ATTRIBUTE, "#k": key, "#v": "v"},
                ExpressionAttributeValues={":e": entry, ":v": entry["v"]},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def collection_ids(self, tenant_id: str, entity_id: str) -> list[str]:
        """The collections that hold the entity, from its local copy (sorted, distinct)."""
        item = (
            _table()
            .get_item(
                Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.COLLECTIONS},
                ConsistentRead=True,
            )
            .get("Item")
        )
        return collection_ids_of((item or {}).get(ITEMS_ATTRIBUTE))

    def get(
        self, tenant_id: str, entity_id: str, *, with_metadata: bool = True
    ) -> dict[str, Any] | None:
        """An entity's ``CORE`` row, with ``metadata`` assembled from its namespaces.

        Metadata is not stored on ``CORE``. Each namespace's alias row
        carries its production value, so assembly is one extra query over the
        alias range. Pass ``with_metadata=False`` when only identity or lifecycle
        fields are needed.
        """
        response = _table().get_item(Key=_core_key(tenant_id, entity_id), ConsistentRead=True)
        item = response.get("Item")
        if not item:
            return None
        core = _strip(item)
        if with_metadata:
            core["metadata"] = self.assemble_metadata(tenant_id, entity_id)
        return core

    #: DynamoDB's ``BatchGetItem`` ceiling: 100 keys per request.
    _BATCH_GET_LIMIT = 100

    #: Rounds of ``UnprocessedKeys`` retry before a batched read gives up.
    _BATCH_GET_ATTEMPTS = 3

    def get_many(self, tenant_id: str, entity_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The ``CORE`` rows among ``entity_ids`` that exist, keyed by id (no metadata).

        Batched (100 keys a request) for a caller that has to ask about many ids at
        once: the OMC import resolves every identifier in a payload before writing.
        A soft-deleted entity is returned like any other; what its status means is the
        caller's decision.

        ``UnprocessedKeys`` is retried a bounded number of times and then RAISES. The
        caller mints whatever this read says is absent, so a silently short answer
        would turn throttling into duplicate entities.
        """
        keys = [
            _core_key(tenant_id, entity_id)
            for entity_id in dict.fromkeys(e for e in entity_ids if e)
        ]
        table_name = ek.data_table_name()
        client = _table().meta.client
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(keys), self._BATCH_GET_LIMIT):
            pending: Any = {
                table_name: {
                    "Keys": keys[start : start + self._BATCH_GET_LIMIT],
                    "ConsistentRead": True,
                }
            }
            for _ in range(self._BATCH_GET_ATTEMPTS):
                response = client.batch_get_item(RequestItems=pending)
                for item in (response.get("Responses") or {}).get(table_name, []):
                    row = _strip(item)
                    found[str(row.get("entity_id"))] = row
                pending = response.get("UnprocessedKeys") or {}
                if not pending.get(table_name):
                    break
            else:
                raise RateLimitedError(
                    "the entities table is throttling reads; retry the request",
                    retry_after=5,
                )
        return found

    def assemble_metadata(self, tenant_id: str, entity_id: str) -> dict[str, Any]:
        """``{namespace: production value}`` for every namespace with a production value."""
        return {
            str(alias["namespace"]): alias["production_value"]
            for alias in self.list_meta_aliases(tenant_id, entity_id)
            if alias.get("namespace") and "production_value" in alias
        }

    def metadata_many(
        self, tenant_id: str, entity_ids: list[str], *, max_workers: int = 8
    ) -> dict[str, dict[str, Any]]:
        """``{entity_id: assembled metadata}`` for a page of entities.

        A list page reads the search projection, which carries no metadata, while its
        cards show the type's list columns and key art from it. Each entity's alias
        range is one query, so a page is run on a small thread pool over the
        low-level client (thread-safe, unlike the resource). An entity whose read
        fails is left out and its card shows empty columns rather than failing the
        page.
        """
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        from boto3.dynamodb.types import TypeDeserializer  # noqa: PLC0415

        wanted = list(dict.fromkeys(e for e in entity_ids if e))
        if not wanted:
            return {}
        # The plain low-level client: these values are hand-marshalled, and the
        # resource's own client would serialize them a second time (see ``_client``).
        client = _client()
        table_name = ek.data_table_name()
        deserializer = TypeDeserializer()

        def one(entity_id: str) -> tuple[str, dict[str, Any] | None]:
            values: dict[str, Any] = {}
            kwargs: dict[str, Any] = {
                "TableName": table_name,
                "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
                "ExpressionAttributeValues": {
                    ":pk": {"S": ek.entity_pk(tenant_id, entity_id)},
                    ":sk": {"S": ek.META_ALIAS},
                },
                "ProjectionExpression": "#ns, production_value",
                "ExpressionAttributeNames": {"#ns": "namespace"},
            }
            try:
                while True:
                    response = client.query(**kwargs)
                    for raw in response.get("Items", []):
                        row = {k: deserializer.deserialize(v) for k, v in raw.items()}
                        if row.get("namespace") and "production_value" in row:
                            values[str(row["namespace"])] = row["production_value"]
                    last = response.get("LastEvaluatedKey")
                    if not last:
                        return entity_id, values
                    kwargs["ExclusiveStartKey"] = last
            except Exception:  # noqa: BLE001 - decoration of a list page only
                logger.warning(
                    "list metadata read failed", extra={"entity_id": entity_id}, exc_info=True
                )
                return entity_id, None

        with ThreadPoolExecutor(max_workers=min(max_workers, len(wanted))) as pool:
            results = list(pool.map(one, wanted))
        return {entity_id: values for entity_id, values in results if values is not None}

    def batch_get(self, tenant_id: str, entity_ids: list[str]) -> dict[str, dict[str, Any]]:
        """``CORE`` rows (no metadata) for many entities in one or more BatchGetItem calls."""
        wanted = list(dict.fromkeys(e for e in entity_ids if e))
        found: dict[str, dict[str, Any]] = {}
        table = _table()
        for start in range(0, len(wanted), 100):
            request = {
                table.name: {
                    "Keys": [_core_key(tenant_id, e) for e in wanted[start : start + 100]],
                    "ConsistentRead": True,
                }
            }
            while request:
                response = _resource().batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(table.name, []):
                    found[str(item.get("entity_id"))] = _strip(item)
                request = response.get("UnprocessedKeys") or {}
        return found

    def create(
        self,
        item: dict[str, Any],
        *,
        ctx: ActivityContext,
        if_absent: bool = False,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Create an entity: ``CORE`` v1, its snapshot, initial metadata and Activity.

        Keys come from ``tenant_id``/``entity_id``; any ``PK``/``SK`` the caller
        supplies is ignored. ``item["metadata"]`` (``{namespace: value}``) is not
        stored on ``CORE``: each namespace becomes production version 1 in the same
        transaction.

        Returns the created entity (with ``metadata``), or ``None`` when it already
        exists and ``if_absent`` is set (idempotent mint).

        Raises:
            ConflictError: the entity exists and ``if_absent`` is not set.
        """
        tenant_id = str(item["tenant_id"])
        entity_id = str(item["entity_id"])
        metadata = dict(item.get("metadata") or {})
        core = {
            k: v
            for k, v in item.items()
            if k not in ("PK", "SK", "metadata") and k not in _INDEX_ATTRIBUTES
        }
        core.setdefault("status", "active")
        core.setdefault("created_by", ctx.actor_id)
        core.setdefault("updated_by", ctx.actor_id)
        core.setdefault("created_at", ctx.occurred_at)
        core.setdefault("updated_at", ctx.occurred_at)
        core.setdefault("provenance", ctx.stamp)

        self._ensure_namespace_count(entity_id, len(metadata))
        write = EntityWrite(tenant_id, ctx)
        write.create_core(core)
        for namespace, value in sorted(metadata.items()):
            version_item = self._meta_version_item(
                tenant_id,
                entity_id,
                namespace,
                1,
                {
                    "value": value,
                    "origin": "create",
                    "created_by": ctx.actor_id,
                    "created_at": ctx.occurred_at,
                    "provenance": ctx.stamp,
                },
            )
            alias_item = self._meta_alias_item(
                tenant_id,
                entity_id,
                namespace,
                {
                    "production": 1,
                    "latest": 1,
                    "production_value": value,
                    "updated_at": ctx.occurred_at,
                },
            )
            ensure_metadata_fits(entity_id, namespace, version_item)
            ensure_metadata_fits(entity_id, namespace, alias_item, kind="alias")
            write.put(
                version_item,
                condition="attribute_not_exists(PK)",
                label=f"exists:{entity_id}",
            )
            write.put(
                alias_item,
                condition="attribute_not_exists(PK)",
                label=f"exists:{entity_id}",
            )
        write.activity(
            entity_id,
            "entity.created",
            core_version=1,
            details={"metadataNamespaces": sorted(metadata)} if metadata else None,
            events=_events(event_for, {**core, "core_version": 1, "metadata": metadata}),
        )
        try:
            write.commit()
        except ConditionFailed as exc:
            if exc.label != f"exists:{entity_id}":
                raise
            if if_absent:
                return None
            raise ConflictError(f"entity '{entity_id}' already exists") from exc
        return {**_strip(core), "core_version": 1, "metadata": metadata}

    def _write_core(
        self,
        tenant_id: str,
        entity_id: str,
        plan: Callable[[dict[str, Any]], tuple[dict[str, Any], list[str]] | None],
        *,
        ctx: ActivityContext,
        kind: str,
        expected_version: int | None = None,
        details: dict[str, Any] | None = None,
        related: list[dict[str, str]] | None = None,
        mode: str = LIVE,
        event_for: EventsFor | None = None,
        index_set: dict[str, str] | None = None,
        index_remove: Iterable[str] = (),
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Read ``CORE``, apply ``plan``, write a new version; ``(before, after)``.

        ``plan(before)`` returns ``(set_fields, remove_fields)`` or ``None`` for "no
        change". ``(None, None)`` means the entity does not exist. Without an
        ``expected_version`` a lost race is re-read and re-planned; with one, the
        caller's version is authoritative and a mismatch raises ``VERSION_CONFLICT``.
        """
        for attempt in range(1, self._UPDATE_ATTEMPTS + 1):
            before = self.get(tenant_id, entity_id, with_metadata=False)
            if before is None:
                return None, None
            planned = plan(before)
            if planned is None:
                return before, None
            set_fields, remove_fields = planned
            set_fields = {
                **{
                    k: v
                    for k, v in set_fields.items()
                    if k not in ("tenant_id", "entity_id", "metadata")
                },
                "updated_at": ctx.occurred_at,
                "updated_by": ctx.actor_id,
            }
            write = EntityWrite(tenant_id, ctx)
            version, after = write.update_core(
                entity_id,
                before,
                set_fields=set_fields,
                remove_fields=remove_fields,
                mode=mode,
                expected_version=expected_version,
                index_set=index_set,
                index_remove=index_remove,
            )
            write.activity(
                entity_id,
                kind,
                core_version=version,
                from_version=version - 1,
                to_version=version,
                fields_changed=changed_fields(before, after),
                details=details,
                related=related,
                events=_events(event_for, after),
            )
            try:
                write.commit()
            except EntityWriteError as exc:
                if (
                    exc.code == VERSION_CONFLICT
                    and expected_version is None
                    and attempt < self._UPDATE_ATTEMPTS
                ):
                    continue
                raise
            return before, _to_decimal(after)
        raise EntityWriteError(VERSION_CONFLICT, entity_id)  # pragma: no cover - loop returns

    def update(
        self,
        tenant_id: str,
        entity_id: str,
        updates: dict[str, Any],
        *,
        ctx: ActivityContext,
        expected_version: int | None = None,
        kind: str = "entity.updated",
        details: dict[str, Any] | None = None,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Apply a partial ``CORE`` update; return the new state, or ``None`` if absent.

        ``updates`` maps snake_case attributes to values (``None`` removes one).
        Metadata is refused: it is written through :meth:`write_metadata`.
        """
        if "metadata" in updates:
            raise ValueError("metadata is not stored on CORE; write it through write_metadata")
        sets = {k: v for k, v in updates.items() if v is not None}
        removes = [k for k, v in updates.items() if v is None]
        before, after = self._write_core(
            tenant_id,
            entity_id,
            lambda _before: (sets, removes),
            ctx=ctx,
            kind=kind,
            expected_version=expected_version,
            details=details,
            event_for=event_for,
        )
        if before is None:
            return None
        return {**(after or before), "metadata": self.assemble_metadata(tenant_id, entity_id)}

    def merge_into(
        self,
        tenant_id: str,
        loser_id: str,
        survivor_id: str,
        updates: dict[str, Any],
        *,
        ctx: ActivityContext,
        details: dict[str, Any] | None = None,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Mark ``loser_id`` merged into ``survivor_id`` in one transaction.

        The loser's ``CORE`` moves to ``merged``; the survivor must be live; a
        ``MERGED#{loser}`` redirect row lands in the survivor's partition; both get
        Activity. Nothing is relocated. Returns the loser's new state, or ``None``
        if the loser does not exist.

        Raises:
            MergeTargetMergedError: the survivor is itself merged.
        """
        before = self.get(tenant_id, loser_id, with_metadata=False)
        if before is None:
            return None
        write = EntityWrite(tenant_id, ctx)
        version, after = write.update_core(
            loser_id,
            before,
            set_fields={
                **{
                    k: v
                    for k, v in updates.items()
                    if k not in ("tenant_id", "entity_id", "metadata")
                },
                "lifecycle_state": "merged",
                "merged_into": survivor_id,
                "updated_at": ctx.occurred_at,
                "updated_by": ctx.actor_id,
            },
        )
        write.check(survivor_id)
        write.put(
            {
                "PK": ek.entity_pk(tenant_id, survivor_id),
                "SK": ek.merged_sk(loser_id),
                "item_type": "merge_redirect",
                "tenant_id": tenant_id,
                "survivor_id": survivor_id,
                "loser_id": loser_id,
                "merged_at": ctx.occurred_at,
            },
            condition="attribute_not_exists(PK)",
            label=f"merged:{loser_id}",
        )
        # Merging two identities lifts any keep-separate decision between them.
        for first, second in ((loser_id, survivor_id), (survivor_id, loser_id)):
            write.delete(
                {"PK": ek.entity_pk(tenant_id, first), "SK": ek.match_exclusion_sk(second)}
            )
        write.activity(
            loser_id,
            "entity.merged",
            core_version=version,
            from_version=version - 1,
            to_version=version,
            fields_changed=changed_fields(before, after),
            related=[{"kind": "entity", "id": survivor_id, "role": "survivor"}],
            details=details,
            events=_events(event_for, after),
        )
        write.activity(
            survivor_id,
            "entity.absorbed",
            role=ROLE_MIRROR,
            related=[{"kind": "entity", "id": loser_id, "role": "merged"}],
        )
        try:
            write.commit()
        except EntityWriteError as exc:
            if exc.entity_id == survivor_id and exc.code == ENTITY_MERGED:
                raise MergeTargetMergedError(survivor_id) from exc
            if exc.entity_id == loser_id and exc.code == NOT_FOUND:
                return None
            raise
        return {**_to_decimal(after), "metadata": self.assemble_metadata(tenant_id, loser_id)}

    def soft_delete(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        ctx: ActivityContext,
        event_for: EventsFor | None = None,
        retention_days: int | None = None,
    ) -> dict[str, Any] | None:
        """Move an entity to Trash (``status = "deleted"``); return the new state.

        Fixes ``purge_at`` now, so a later retention change affects new
        Trash entries only, and adds the ``GSI_TRASH`` keys the purge sweeper reads.
        Relationships and key art stay. An entity already in Trash is returned
        unchanged. ``None`` if absent.
        """
        days = retention_days if retention_days is not None else trash_retention_days()
        purge_at = _iso_after_days(ctx.occurred_at, days)
        self.register_trash_tenant(tenant_id)

        def plan(before: dict[str, Any]):
            if before.get("status") == "deleted":
                return None
            return {
                "status": "deleted",
                "deleted_at": ctx.occurred_at,
                "deleted_by": ctx.actor_id,
                "purge_at": purge_at,
            }, []

        before, after = self._write_core(
            tenant_id,
            entity_id,
            plan,
            ctx=ctx,
            kind="entity.trashed",
            event_for=event_for,
            index_set=ek.trash_keys(tenant_id, entity_id, purge_at),
            mode=NOT_PURGING,
        )
        if before is None:
            return None
        return after or before

    def register_trash_tenant(self, tenant_id: str) -> None:
        """Record that *tenant_id* has used Trash, so the purge sweeper visits it.

        One small idempotent row per tenant in one control partition: the sweeper
        reads that partition instead of discovering tenants by scanning.
        """
        _control().put_item(
            Item={"PK": TRASH_TENANTS_PK, "SK": f"TENANT#{tenant_id}", "tenant_id": tenant_id}
        )

    def trash_tenants(self) -> list[str]:
        tenants: list[str] = []
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(TRASH_TENANTS_PK)}
        while True:
            response = _control().query(**kwargs)
            tenants.extend(str(i["tenant_id"]) for i in response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return tenants
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def restore(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        ctx: ActivityContext,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Bring an entity back from Trash; return the new state.

        Allowed only while ``status`` is ``deleted``: a purging entity cannot come
        back. Reserved identity keys were never released, so nothing is re-claimed.
        ``None`` if absent; ``EntityWriteError(NOT_IN_TRASH)`` if it is not in Trash.
        """
        before = self.get(tenant_id, entity_id, with_metadata=False)
        if before is None:
            return None
        if before.get("status") != "deleted":
            code = ENTITY_PURGING if before.get("status") == "purging" else NOT_IN_TRASH
            raise EntityWriteError(code, entity_id)
        _, after = self._write_core(
            tenant_id,
            entity_id,
            lambda b: (
                ({"status": "active"}, ["deleted_at", "purge_at"])
                if b.get("status") == "deleted"
                else None
            ),
            ctx=ctx,
            kind="entity.restored",
            event_for=event_for,
            index_remove=("TRASH_PK", "TRASH_SK"),
            mode=DELETED,
        )
        return after

    def claim_purge(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        ctx: ActivityContext,
        job: dict[str, Any],
        from_trash: bool,
    ) -> bool:
        """Move ``CORE`` to ``purging`` and create the purge job, in one transaction.

        *job* is the control-table job/tombstone row (keys included). With
        *from_trash* the entity must be in Trash (sweeper, permanent delete, Empty
        trash); otherwise (erasure) any state but purging. ``False`` when the entity
        is absent, not in the required state, or already being purged.
        """
        before = self.get(tenant_id, entity_id, with_metadata=False)
        if before is None or before.get("status") == "purging":
            return False
        if from_trash and before.get("status") != "deleted":
            return False
        write = EntityWrite(tenant_id, ctx)
        write.update_core(
            entity_id,
            before,
            set_fields={"status": "purging", "purge_started_at": ctx.occurred_at},
            mode=DELETED if from_trash else NOT_PURGING,
            index_remove=("TRASH_PK", "TRASH_SK"),
        )
        write.put(job, table="control", condition="attribute_not_exists(PK)", label="purge-job")
        try:
            write.commit()
        except (EntityWriteError, ConditionFailed):
            return False
        return True

    def partition_page(
        self, tenant_id: str, entity_id: str, *, limit: int = 90
    ) -> list[dict[str, str]]:
        """Up to *limit* keys of the entity's partition other than ``CORE``."""
        response = _table().query(
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id)),
            ProjectionExpression="PK, SK",
            ConsistentRead=True,
            Limit=limit + 1,
        )
        keys = [
            {"PK": i["PK"], "SK": i["SK"]} for i in response.get("Items", []) if i["SK"] != ek.CORE
        ]
        return keys[:limit]

    def delete_keys(self, keys: list[dict[str, str]]) -> int:
        """Delete data-table rows by key (purge only). Returns how many were sent."""
        with _table().batch_writer() as batch:
            for key in keys:
                batch.delete_item(Key=key)
        return len(keys)

    def delete_purged_core(self, tenant_id: str, entity_id: str) -> bool:
        """Delete ``CORE`` last, only while it is ``purging``. ``False`` if already gone."""
        try:
            _table().delete_item(
                Key=_core_key(tenant_id, entity_id),
                ConditionExpression="#st = :p",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":p": "purging"},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return False
        return True

    def list_trash(
        self, tenant_id: str, *, limit: int, after: str | None = None, until: str | None = None
    ) -> list[str]:
        """Trash sort keys (``{purgeAt}#{entityId}``), soonest purge first.

        One bounded query per shard (at most *limit* rows each), merged; *after*
        continues a page, *until* stops at a cutoff (inclusive). Never a scan.
        """
        found: list[str] = []
        for shard in range(ek.SHARDS):
            condition = Key("TRASH_PK").eq(ek.trash_pk(tenant_id, shard))
            if after and until:
                condition &= Key("TRASH_SK").between(after + "\x00", until)
            elif after:
                condition &= Key("TRASH_SK").gt(after)
            elif until:
                condition &= Key("TRASH_SK").lte(until)
            response = _table().query(
                IndexName=ek.TRASH_INDEX,
                KeyConditionExpression=condition,
                Limit=limit,
            )
            found.extend(str(i["TRASH_SK"]) for i in response.get("Items", []))
        return sorted(found)[:limit]

    def count_trash(self, tenant_id: str, *, until: str) -> tuple[int, str]:
        """``(count, last sort key)`` of Trash entries up to *until*, paging every shard."""
        count, last = 0, ""
        for shard in range(ek.SHARDS):
            kwargs: dict[str, Any] = {
                "IndexName": ek.TRASH_INDEX,
                "KeyConditionExpression": Key("TRASH_PK").eq(ek.trash_pk(tenant_id, shard))
                & Key("TRASH_SK").lte(until),
                "Select": "COUNT",
            }
            while True:
                response = _table().query(**kwargs)
                count += int(response.get("Count") or 0)
                if not response.get("LastEvaluatedKey"):
                    break
                kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
            del kwargs["Select"]
            kwargs.pop("ExclusiveStartKey", None)
            top = _table().query(**kwargs, ScanIndexForward=False, Limit=1).get("Items", [])
            if top:
                last = max(last, str(top[0]["TRASH_SK"]))
        return count, last

    # -----------------------------------------------------------------
    # Merge redirects
    # -----------------------------------------------------------------

    def merged_losers(self, tenant_id: str, survivor_id: str) -> list[str]:
        """Entities merged into *survivor_id* (its ``MERGED#`` rows). One query."""
        ids: list[str] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, survivor_id))
            & Key("SK").begins_with(ek.MERGED),
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            ids.extend(str(i.get("loser_id") or "") for i in response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return [i for i in ids if i]
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def retire_merge_redirect(
        self, tenant_id: str, loser_id: str, survivor_id: str, *, ctx: ActivityContext
    ) -> bool:
        """Mark *loser_id*'s redirect to a survivor being purged as dead.

        The loser stays ``merged`` but loses ``merged_into`` and gains
        ``redirect_purged_at``, so a read that follows it stops at the loser instead of
        walking to an entity that no longer exists. One transaction with an Activity row.
        Idempotent: ``False`` when the loser is gone, is not merged into *survivor_id*
        (never merged, already retired, or re-pointed) or was changed concurrently.
        """
        before = self.get(tenant_id, loser_id, with_metadata=False)
        if (
            before is None
            or before.get("lifecycle_state") != "merged"
            or str(before.get("merged_into") or "") != survivor_id
        ):
            return False
        write = EntityWrite(tenant_id, ctx)
        version, after = write.update_core(
            loser_id,
            before,
            set_fields={
                "redirect_purged_at": ctx.occurred_at,
                "updated_at": ctx.occurred_at,
                "updated_by": ctx.actor_id,
            },
            remove_fields=("merged_into",),
            mode=NOT_PURGING,
        )
        write.activity(
            loser_id,
            "entity.updated",
            core_version=version,
            from_version=version - 1,
            to_version=version,
            fields_changed=changed_fields(before, after),
            details={"reason": "survivor_purged"},
        )
        try:
            write.commit()
        except (EntityWriteError, ConditionFailed):
            return False
        return True

    def delete_merge_redirect(self, tenant_id: str, survivor_id: str, loser_id: str) -> None:
        _table().delete_item(
            Key={"PK": ek.entity_pk(tenant_id, survivor_id), "SK": ek.merged_sk(loser_id)}
        )

    def resolve_survivor(
        self, tenant_id: str, entity_id: str, cache: dict[str, str] | None = None
    ) -> str:
        """Follow ``merged_into`` to the surviving entity; at most :data:`MAX_REDIRECT_DEPTH`.

        *cache* is per request. A chain longer than the cap, or a broken link, stops
        at the last entity it could read.
        """

        def merged_into(current: str) -> str:
            core = self.get(tenant_id, current, with_metadata=False)
            if not core or core.get("lifecycle_state") != "merged":
                return ""
            return str(core.get("merged_into") or "")

        return follow_redirects(entity_id, merged_into, cache=cache)

    def page_relationships_with_merged(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        directions: frozenset[str] | None = None,
        relationship_type: str | None = None,
        counterpart_id: str | None = None,
        page_size: int = RELATIONSHIP_PAGE_MAX,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One page of the survivor's links: its own plus each absorbed entity's.

        Returns ``(rows, next_cursor)``; ``next_cursor`` is ``None`` after the last page.

        **Bounded per call, whatever the entity's degree.** An organisation linked from
        every live hour holds thousands of rows; reading them all, and resolving and
        decorating every one, ran ``GET /entities/{id}/relationships`` past API
        Gateway's 29 s on every call. A page now reads at most ``page_size`` matching
        rows and at most :data:`_RELATIONSHIP_PAGE_QUERIES` DynamoDB pages (1 MB each),
        then stops and hands back a cursor, so its cost does not grow with the degree.

        The filters run in DynamoDB (``FilterExpression``), so a row that does not match
        is never returned to, deserialised by or resolved in the Lambda:

        - ``directions``: the stored ``direction`` of the row (``self`` included by the
          route for either side);
        - ``relationship_type``: one type;
        - ``counterpart_id``: links whose other endpoint is that id, or an entity merged
          into it (its ``MERGED#`` rows, one query).

        The partitions are walked survivor first, then each absorbed entity in
        ``MERGED#`` order. The cursor holds the partition's position and the sort key of
        the last row returned, never a partition key, so it cannot address another
        tenant's or another entity's rows.

        Counterparts are resolved through redirects. A loser's row is dropped when the
        survivor holds the same link (the id the link would have between the resolved
        endpoints, read from the survivor's partition), and rows are deduplicated by
        (type, resolved endpoints, anchors) within the page. Two losers holding the same
        link that the survivor does not can therefore read twice across pages.
        """
        losers = self.merged_losers(tenant_id, entity_id)
        owners = [entity_id, *losers]
        state = _decode_cursor(cursor) or {}
        try:
            index = int(state.get("p", 0))
        except (TypeError, ValueError):
            index = 0
        after = state.get("sk") if isinstance(state.get("sk"), str) else None
        if index < 0 or index >= len(owners):
            return [], None

        condition = None
        if directions is not None:
            condition = Attr("direction").is_in(sorted(directions))
        if relationship_type:
            clause = Attr("relationship_type").eq(relationship_type)
            condition = clause if condition is None else condition & clause
        if counterpart_id:
            counterparts = sorted({counterpart_id, *self.merged_losers(tenant_id, counterpart_id)})
            clause = Attr("source_id").is_in(counterparts) | Attr("target_id").is_in(counterparts)
            condition = clause if condition is None else condition & clause

        found: list[tuple[int, dict[str, Any]]] = []
        next_state: dict[str, Any] | None = None
        queries = 0
        while index < len(owners):
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, owners[index]))
                & Key("SK").begins_with(ek.REL),
                "ConsistentRead": True,
            }
            if condition is not None:
                kwargs["FilterExpression"] = condition
            else:
                # Unfiltered, every evaluated row is returned: read no more than the page.
                kwargs["Limit"] = page_size - len(found)
            if after:
                kwargs["ExclusiveStartKey"] = {
                    "PK": ek.entity_pk(tenant_id, owners[index]),
                    "SK": after,
                }
            response = _table().query(**kwargs)
            queries += 1
            items = response.get("Items", [])
            room = page_size - len(found)
            found.extend((index, item) for item in items[:room])
            if len(items) > room:
                next_state = {"p": index, "sk": str(items[room - 1]["SK"])}
                break
            last = response.get("LastEvaluatedKey")
            if last:
                after = str(last["SK"])
            else:
                index, after = index + 1, None
            if len(found) >= page_size or queries >= _RELATIONSHIP_PAGE_QUERIES:
                if index < len(owners):
                    next_state = {"p": index, "sk": after} if after else {"p": index}
                break

        rows = self._resolve_page(tenant_id, entity_id, owners, found)
        return rows, _encode_cursor(next_state)

    def _resolve_page(
        self,
        tenant_id: str,
        entity_id: str,
        owners: list[str],
        found: list[tuple[int, dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """Resolve one page's counterparts and drop the links the survivor already holds."""
        absorbed = set(owners)
        cache: dict[str, str] = {}
        raw = [_strip(item) for _, item in found]
        self._prime_survivors(tenant_id, raw, absorbed, cache)
        resolved: list[tuple[int, dict[str, Any]]] = []
        for (index, _), row in zip(found, raw, strict=True):
            row = dict(row)
            for side in ("source", "target"):
                endpoint = str(row.get(f"{side}_id") or "")
                if row.get(f"{side}_type") == _ASSET_ENDPOINT_TYPE or not endpoint:
                    continue
                row[f"{side}_id"] = (
                    entity_id
                    if endpoint in absorbed
                    else self.resolve_survivor(tenant_id, endpoint, cache)
                )
            resolved.append((index, row))
        held = self._survivor_holds(tenant_id, entity_id, [r for i, r in resolved if i > 0])
        seen: set[tuple] = set()
        merged: list[dict[str, Any]] = []
        for index, row in resolved:
            if index > 0 and _survivor_link_id(tenant_id, row) in held:
                continue
            metadata = row.get("metadata") or {}
            key = (
                row.get("relationship_type"),
                row.get("source_id"),
                row.get("target_id"),
                str(metadata.get("startTime") or metadata.get("startDate") or ""),
                str(metadata.get("endTime") or metadata.get("endDate") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)
        return merged

    def _survivor_holds(
        self, tenant_id: str, entity_id: str, loser_rows: list[dict[str, Any]]
    ) -> set[str]:
        """Which of the loser rows' survivor-side link ids exist in the survivor's partition."""
        wanted = sorted({i for i in (_survivor_link_id(tenant_id, r) for r in loser_rows) if i})
        held: set[str] = set()
        table = _table()
        pk = ek.entity_pk(tenant_id, entity_id)
        for start in range(0, len(wanted), 100):
            request = {
                table.name: {
                    "Keys": [{"PK": pk, "SK": ek.rel_sk(i)} for i in wanted[start : start + 100]],
                    "ConsistentRead": True,
                    "ProjectionExpression": "SK",
                }
            }
            while request:
                response = _resource().batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(table.name, []):
                    held.add(str(item["SK"]).removeprefix(ek.REL))
                request = response.get("UnprocessedKeys") or {}
        return held

    def _prime_survivors(
        self,
        tenant_id: str,
        rows: list[dict[str, Any]],
        absorbed: set[str],
        cache: dict[str, str],
    ) -> None:
        """Resolve every counterpart that is not merged in one batched read.

        :meth:`resolve_survivor` reads one ``CORE`` row per counterpart. An entity
        linked from every live hour has well over a thousand distinct counterparts,
        and one GetItem each ran the list past API Gateway's 29 s and answered 504.
        Most counterparts are not merged, so a BatchGet settles them, 100 a call; only
        a merged one (or one the batch could not read) still walks its chain.
        """
        wanted: set[str] = set()
        for row in rows:
            for side in ("source", "target"):
                endpoint = str(row.get(f"{side}_id") or "")
                if row.get(f"{side}_type") == _ASSET_ENDPOINT_TYPE or not endpoint:
                    continue
                if endpoint not in absorbed and endpoint not in cache:
                    wanted.add(endpoint)
        if not wanted:
            return
        for endpoint, core in self.batch_get(tenant_id, sorted(wanted)).items():
            if core.get("lifecycle_state") != "merged":
                cache[endpoint] = endpoint

    def list_core_versions(
        self, tenant_id: str, entity_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Core version snapshots, newest first, one page at a time."""
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.CORE_VERSION),
            "ScanIndexForward": False,
            "Limit": limit,
            "ConsistentRead": True,
        }
        start = _decode_cursor(cursor)
        if start:
            kwargs["ExclusiveStartKey"] = start
        response = _table().query(**kwargs)
        return [_strip(i) for i in response.get("Items", [])], _encode_cursor(
            response.get("LastEvaluatedKey")
        )

    def get_core_version(
        self, tenant_id: str, entity_id: str, version: int
    ) -> dict[str, Any] | None:
        """One immutable core snapshot, or ``None``."""
        response = _table().get_item(
            Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.core_version_sk(version)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _strip(item) if item else None

    def enumerate_entity_ids(
        self, tenant_id: str, *, cursor: str | None = None, limit: int = 500
    ) -> tuple[list[str], str | None]:
        """Page every entity id in a tenant through ``GSI_ENTITY_ENUM``.

        Maintenance and rebuild only (product browse is OpenSearch). The cursor walks
        the 16 shards in order; ``None`` means every shard is exhausted.
        """
        state = _decode_cursor(cursor) or {"shard": 0}
        shard = int(state.get("shard", 0))
        start_key = state.get("key")
        ids: list[str] = []
        while shard < ek.SHARDS and len(ids) < limit:
            kwargs: dict[str, Any] = {
                "IndexName": ek.ENUM_INDEX,
                "KeyConditionExpression": Key("ENUM_PK").eq(
                    f"TENANT#{tenant_id}#SHARD#{shard:02d}"
                ),
                "Limit": limit - len(ids),
            }
            if start_key:
                kwargs["ExclusiveStartKey"] = start_key
            response = _table().query(**kwargs)
            ids.extend(
                str(i["ENUM_SK"]).removeprefix(_ENUM_SK_PREFIX) for i in response.get("Items", [])
            )
            start_key = response.get("LastEvaluatedKey")
            if not start_key:
                shard += 1
        if shard >= ek.SHARDS:
            return ids, None
        return ids, _encode_cursor({"shard": shard, "key": start_key})

    # -----------------------------------------------------------------
    # Versioned metadata
    #
    # In the entity partition: ``META#V#{ns}#{n:012d}`` (immutable versions) and
    # ``META#A#{ns}`` (pointers plus the production value). Reading aliases never
    # touches version rows.
    # -----------------------------------------------------------------

    @staticmethod
    def _meta_version_item(
        tenant_id: str, entity_id: str, namespace: str, version: int, record: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            **{k: v for k, v in record.items() if v is not None},
            "PK": ek.entity_pk(tenant_id, entity_id),
            "SK": ek.meta_version_sk(namespace, version),
            "entity_type": "meta_version",
            "tenant_id": tenant_id,
            "resource_id": entity_id,
            "namespace": namespace,
            "version": version,
            "meta_version": version,
        }

    @staticmethod
    def _meta_alias_item(
        tenant_id: str, entity_id: str, namespace: str, alias: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            **{k: v for k, v in alias.items() if v is not None},
            "PK": ek.entity_pk(tenant_id, entity_id),
            "SK": ek.meta_alias_sk(namespace),
            "entity_type": "meta_alias",
            "tenant_id": tenant_id,
            "resource_id": entity_id,
            "namespace": namespace,
        }

    def get_meta_alias(
        self, tenant_id: str, entity_id: str, namespace: str
    ) -> dict[str, Any] | None:
        """Strongly-consistent read of the per-(entity, namespace) alias row."""
        response = _table().get_item(
            Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.meta_alias_sk(namespace)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _strip(item) if item else None

    def list_meta_versions(
        self, tenant_id: str, entity_id: str, namespace: str
    ) -> list[dict[str, Any]]:
        """A namespace's MetaVersion rows in ascending version order."""
        rows = _query_all(
            _table(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.meta_namespace_prefix(namespace)),
            ConsistentRead=True,
        )
        return sorted(
            (_strip(r) for r in rows),
            key=lambda r: int(r.get("meta_version", r.get("version", 0))),
        )

    def list_meta_aliases(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Every namespace alias row for one entity — one query over the alias range."""
        rows = _query_all(
            _table(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.META_ALIAS),
            ConsistentRead=True,
        )
        return [_strip(r) for r in rows]

    def get_meta_version(
        self, tenant_id: str, entity_id: str, namespace: str, n: int
    ) -> dict[str, Any] | None:
        """Point-read a single immutable MetaVersion row (or ``None``)."""
        response = _table().get_item(
            Key={
                "PK": ek.entity_pk(tenant_id, entity_id),
                "SK": ek.meta_version_sk(namespace, n),
            },
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _strip(item) if item else None

    def write_metadata(
        self,
        tenant_id: str,
        entity_id: str,
        writes: list[MetadataWrite],
        *,
        ctx: ActivityContext,
        core_before: dict[str, Any] | None = None,
        core_updates: dict[str, Any] | None = None,
        extend: Callable[[EntityWrite], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Commit one or more namespace writes for one entity in one transaction.

        ``extend`` receives the :class:`EntityWrite` just before it commits, so a
        caller can add its own rows (key art's ``ART#`` rows) to the same
        transaction. Limits (256 KB per version, 32 namespaces) are checked first.

        Each write is its own sub-operation with its own Activity row (so the read
        side can filter rows by namespace grant). ``core_updates`` (for example a
        changed compliance status) update ``CORE`` in the same transaction;
        otherwise ``CORE`` is only condition-checked.

        Raises:
            ConditionFailed: ``version:{ns}`` or ``alias:{ns}`` — a concurrent writer
                moved the namespace; the caller re-reads and re-plans.
        """
        if not writes:
            return []
        for item in writes:
            if item.record is not None and item.version is not None:
                ensure_metadata_fits(
                    entity_id,
                    item.namespace,
                    self._meta_version_item(
                        tenant_id, entity_id, item.namespace, item.version, item.record
                    ),
                )
            ensure_metadata_fits(
                entity_id,
                item.namespace,
                self._meta_alias_item(tenant_id, entity_id, item.namespace, item.alias),
                kind="alias",
            )
        # Only a write that may CREATE a namespace can break the per-entity cap, so
        # only that write pays for the alias read.
        if any(w.expected_latest is None or w.expected_latest is ANY_ALIAS for w in writes):
            existing = {
                str(a.get("namespace")) for a in self.list_meta_aliases(tenant_id, entity_id)
            }
            incoming = {w.namespace for w in writes} - existing
            if incoming:
                self._ensure_namespace_count(entity_id, len(existing) + len(incoming))
        write = EntityWrite(tenant_id, ctx)
        if core_updates and core_before is not None:
            write.update_core(
                entity_id,
                core_before,
                set_fields={
                    **core_updates,
                    "updated_at": ctx.occurred_at,
                    "updated_by": ctx.actor_id,
                },
            )
        else:
            write.check(entity_id)
        for index, item in enumerate(writes):
            namespace = item.namespace
            if item.record is not None and item.version is not None:
                write.put(
                    self._meta_version_item(
                        tenant_id, entity_id, namespace, item.version, item.record
                    ),
                    condition="attribute_not_exists(PK)",
                    label=f"version:{namespace}",
                )
            alias_item = self._meta_alias_item(tenant_id, entity_id, namespace, item.alias)
            if item.expected_latest is ANY_ALIAS:
                write.put(alias_item, label=f"alias:{namespace}")
            elif item.expected_latest is None:
                write.put(
                    alias_item, condition="attribute_not_exists(PK)", label=f"alias:{namespace}"
                )
            elif item.expected_latest is NO_LATEST:
                write.put(
                    alias_item,
                    condition="attribute_exists(PK) AND attribute_not_exists(#lt)",
                    names={"#lt": "latest"},
                    label=f"alias:{namespace}",
                )
            else:
                write.put(
                    alias_item,
                    condition="#lt = :lt",
                    names={"#lt": "latest"},
                    values={":lt": item.expected_latest},
                    label=f"alias:{namespace}",
                )
            sub = ctx if len(writes) == 1 else ctx.child(index)
            write.activity(
                entity_id,
                item.kind,
                ctx=sub,
                namespace=namespace,
                from_version=item.from_version,
                to_version=item.to_version,
                details=item.details,
                events=list(item.events) or None,
            )
        if extend is not None:
            extend(write)
        return write.commit()

    @staticmethod
    def _ensure_namespace_count(entity_id: str, count: int) -> None:
        """Refuse an entity with more than 32 metadata namespaces."""
        if count > MAX_METADATA_NAMESPACES:
            raise EntityWriteError(
                ENTITY_TOO_LARGE,
                entity_id,
                details={
                    "limit": "metadata_namespaces",
                    "maxNamespaces": MAX_METADATA_NAMESPACES,
                },
            )

    @staticmethod
    def _build_update_expr(updates: dict[str, Any], prefix: str) -> dict[str, Any]:
        """Build an ``Update`` fragment: SET for non-None values, REMOVE for None.

        Names/values are namespaced by ``prefix`` so two Updates in one transaction
        never collide on placeholder ids.
        """
        set_parts: list[str] = []
        remove_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        for idx, (key, value) in enumerate(updates.items()):
            name = f"#{prefix}{idx}"
            names[name] = key
            if value is None:
                remove_parts.append(name)
            else:
                val = f":{prefix}{idx}"
                values[val] = value
                set_parts.append(f"{name} = {val}")
        expr = ""
        if set_parts:
            expr += "SET " + ", ".join(set_parts)
        if remove_parts:
            expr += (" " if expr else "") + "REMOVE " + ", ".join(remove_parts)
        return {"expr": expr, "names": names, "values": values}

    # -----------------------------------------------------------------
    # Entity-type projection (catalog for GET /entities/types)
    # -----------------------------------------------------------------
    # These rows are a read projection of Schema Service ``scope=entity``
    # types, maintained by the schema-event consumer worker. Keyed by the
    # source schema id so deprecate/archive (which carry only schema_id) can
    # target the row without knowing the slug.

    def upsert_entity_type(
        self,
        tenant_id: str,
        schema_id: str,
        *,
        slug: str,
        display_name: str,
        plural_display_name: str | None = None,
        icon: str | None = None,
        title_field: str | None = None,
        subtitle_field: str | None = None,
        thumbnail_field: str | None = None,
        geo_field: str | None = None,
        color: str | None = None,
        list_columns: list[str] | None = None,
        field_display: list[dict[str, str]] | None = None,
        unnamed_keys: str = "more",
        ontology_refs: list[str] | None = None,
        status: str = "active",
        origin: str = "tenant",
        source_updated_at: str | None = None,
        major_statuses: dict[str, str] | None = None,
        majors_revision: int | None = None,
        fields: list[dict[str, Any]] | None = None,
        open_version: bool = False,
        loose_blob_index: bool = False,
        settings_seq: int = 0,
    ) -> bool:
        """Create/replace an entity-type projection row.

        ``open_version`` and ``loose_blob_index`` are the live version's closure switch and the
        block's loose-blob switch; the entity indexer reads them to put a type's loose keys in
        ``metadata.{ns}._loose``. ``settings_seq`` is the block ``publish_seq`` the switch value
        is current as of, so a publish processed after a newer settings change keeps the newer
        switch (the caller carries it, see :meth:`set_entity_type_loose_blob_index`).

        ``slug`` is the entity type's stable id (the schema ``name``) used as
        an entity's ``entity_type_id``. ``schema_id`` is the row key.
        ``origin`` is ``system`` for rows in the reserved ``SYSTEM`` tenant
        partition, else ``tenant`` — it drives section ordering and the
        system-wins dedupe in ``GET /entities/types``.

        ``plural_display_name`` and ``icon`` come from the source schema's
        presentation block. ``icon`` is written only when supplied so the read
        path's own default applies rather than a hardcoded one here; the plural
        still falls back to the singular, which is wrong often enough in English
        that the schema is expected to state it.

        ``title_field`` / ``subtitle_field`` / ``thumbnail_field`` are the
        presentation block's field-role pointers — written only
        when present, like ``icon``. The read-plane projection worker resolves
        an entity's display sub-doc (title/subtitle/thumbnail) against these
        bindings; absent bindings fall back to the platform default
        (title = ``name``).

        ``color`` is the block's authored identity hue, projected
        so ``GET /entities/types`` can carry the whole block instead of only the
        bits the list page happened to need. It is an UNVALIDATED string by
        contract (the Schema Service permits anything), so no consumer may paint
        it unclamped — see `config/identity-hues.ts`.

        ``list_columns`` is the block's ordered summary-column list.
        Projected for the same reason ``color`` was: the Entities surface renders a card
        per entity and the columns it shows are the TYPE's decision, so the catalog has to
        carry them or every card would have to read the Schema Service. An empty list is
        stored as absent rather than as ``[]`` — the surface's "the type named no columns,
        so show none" branch and "this type has no Block at all" are the same outcome, and
        one representation for it keeps ``is_empty`` honest.

        Every write is a full ``put_item``: a republish therefore REPLACES the
        row, so clearing a pointer in the source schema clears it here. That is
        what makes re-projection free rather than something this method has to
        model.

        ``source_updated_at`` is the ordering fact. TWO event families now feed
        this row (``BlockVersionPublished`` and ``BlockPresentationUpdated``),
        EventBridge→SQS is at-least-once and UNORDERED, and a full-row replace
        is last-writer-wins — so a redelivered stale publish arriving after a
        newer presentation PATCH would silently revert it. When the event
        carries the timestamp, the put is CONDITIONAL on it (same pattern as
        the schema pointer upsert); a stale write is swallowed as a no-op and
        reported ``False``. A V1 event carries none, and writes
        unconditionally — the V1 path has a single producer, so there is
        nothing to order against.

        ``major_statuses`` is ``{str(major): "active" | "deprecated"}`` for the source block's
        resolvable majors, and ``resolvable_major`` is derived from it on every write
        (:func:`resolvable_major_of`). The caller carries the stored value through a
        republish or a presentation edit, because this put replaces the row; the
        version-level lifecycle events change it through :meth:`set_entity_type_majors`.

        Returns ``True`` when the row was written, ``False`` when the write was
        refused as stale.
        """
        item = {
            "PK": f"TENANT#{tenant_id}",
            "SK": f"{_ENTITY_TYPE_SK_PREFIX}{schema_id}",
            "entity_type_id": slug,
            "display_name": display_name,
            "plural_display_name": plural_display_name or display_name,
            "status": status,
            "origin": origin,
            "source_schema_id": schema_id,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        if icon:
            item["icon"] = icon
        if title_field:
            item["title_field"] = title_field
        if subtitle_field:
            item["subtitle_field"] = subtitle_field
        if thumbnail_field:
            item["thumbnail_field"] = thumbnail_field
        if geo_field:
            # The geo display role (the type's geoPoint); read by the read-plane
            # display builder exactly as it reads `thumbnail_field`.
            item["geo_field"] = geo_field
        if color:
            item["color"] = color
        if list_columns:
            # Written as a list of strings. Order is the whole point — it is the order the
            # author put the columns in, and the card renders the first N in that order.
            item["list_columns"] = [str(column) for column in list_columns if column]
        if field_display:
            # Display only: the order a detail card draws a type's fields in, and each one's
            # state. The author's order, so kept as given; absent rather than `[]`.
            item["field_display"] = [
                {"name": str(entry["name"]), "show": str(entry.get("show") or "card")}
                for entry in field_display
                if entry.get("name")
            ]
        if unnamed_keys == "hidden":
            # Absent means `more`, the default.
            item["unnamed_keys"] = "hidden"
        if ontology_refs:
            # Interop annotation (`omc:NarrativeLocation`); absent rather than `[]`
            # when the type names none, like `list_columns`.
            item["ontology_refs"] = [str(ref) for ref in ontology_refs if ref]
        if fields is not None:
            # The type's field summary (`domain.field_summary`): what the view validator and
            # the wizard judge bindings against, read here instead of resolving the compiled
            # artifact. Absent, never `[]`, when the event carried none, which reads back
            # as UNKNOWN; `[]` would claim the type declares no fields.
            item["fields"] = fields
        if open_version:
            item["open"] = True
        if loose_blob_index:
            item["loose_blob_index"] = True
        if settings_seq:
            item["settings_seq"] = int(settings_seq)
        if major_statuses:
            item["major_statuses"] = dict(major_statuses)
            resolvable = resolvable_major_of(major_statuses)
            if resolvable is not None:
                item["resolvable_major"] = resolvable
        if majors_revision is not None:
            item["majors_revision"] = majors_revision
        if source_updated_at is None:
            _control().put_item(Item=item)
            return True
        # Normalised so the string comparison below orders chronologically — see
        # `_sortable_stamp` for the whole-second inversion it exists to close.
        normalised = _sortable_stamp(source_updated_at)
        if normalised is None:
            # Unorderable. Write the projection — dropping it would lose the presentation
            # this event carries — but store NO stamp and impose no condition: a value that
            # cannot be compared must not become the thing every later write is compared
            # against, or this row freezes for good (see `_sortable_stamp`). Ordering
            # resumes at the next well-formed event via the `not_exists()` arm.
            logger.warning(
                "Entity-type projection carried an unparseable ordering stamp; wrote it "
                "without one rather than poisoning the monotonic guard",
                extra={
                    "tenant_id": tenant_id,
                    "schema_id": schema_id,
                    "slug": slug,
                    "source_updated_at": source_updated_at,
                },
            )
            _control().put_item(Item=item)
            return True
        source_updated_at = normalised
        item["source_updated_at"] = source_updated_at
        try:
            _control().put_item(
                Item=item,
                ConditionExpression=(
                    Attr("source_updated_at").not_exists()
                    | Attr("source_updated_at").lte(source_updated_at)
                ),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            logger.info(
                "Skipped stale entity-type projection write",
                extra={
                    "tenant_id": tenant_id,
                    "schema_id": schema_id,
                    "slug": slug,
                    "source_updated_at": source_updated_at,
                },
            )
            return False
        return True

    def set_entity_type_loose_blob_index(
        self, tenant_id: str, schema_id: str, *, enabled: bool, seq: int
    ) -> bool:
        """Move a live type row's loose-blob switch in place, ordered on the block's ``publish_seq``.

        Only a live row (present, not a tombstone) with no newer ``settings_seq`` changes. Returns
        ``False`` for a row that is absent or already newer: an absent row has no switch to move,
        and the publish that creates it carries the block's switch as of its own ``publish_seq``.
        """
        try:
            _control().update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": f"{_ENTITY_TYPE_SK_PREFIX}{schema_id}"},
                UpdateExpression="SET loose_blob_index = :on, settings_seq = :seq",
                ConditionExpression=(
                    "attribute_exists(entity_type_id) AND attribute_not_exists(removed) AND "
                    "(attribute_not_exists(settings_seq) OR settings_seq <= :seq)"
                ),
                ExpressionAttributeValues={":on": bool(enabled), ":seq": int(seq)},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return False
        return True

    def remove_entity_type(
        self, tenant_id: str, schema_id: str, *, removed_at: str | None = None
    ) -> bool:
        """Withdraw a tenant entity-type projection, leaving a stamped TOMBSTONE.

        A hard delete could not stay withdrawn. Removal and presentation edits arrive on
        one at-least-once queue, so an edit emitted while the block was still ACTIVE can be
        redelivered after the retire; it carries ``status: active`` (true when it was
        emitted), passes the consumer's status gate, and its conditional write then finds no
        row — the ``not_exists()`` arm — so it RECREATED the type the retire had removed.
        A withdrawn type reappearing in ``GET /entities/types`` is the visible symptom.

        The tombstone is a row rather than a separate marker so the monotonic guard already
        on :meth:`upsert_entity_type` does the work, with no second comparison to keep in
        step: the stale edit's stamp is older than the removal's, so its write is refused
        exactly like any other stale projection, while a genuine re-publish carries a newer
        stamp and replaces the tombstone. Readers exclude it (see :meth:`list_entity_types`),
        so it is invisible above this layer.

        ``removed_at`` should be the removal event's own emission time. When present, the
        write is conditional on it exactly as a projection write is, because the hazard runs
        BOTH ways: a retire delayed behind a legitimate re-publish would otherwise withdraw
        a type that was deliberately brought back. Without a stamp the row is still written
        but carries none and imposes no condition, which degrades to the previous behaviour
        rather than inventing an ordering fact — a locally generated clock read is not
        comparable with producer stamps, and a tombstone stamped LATER than it happened
        would refuse a re-publish that legitimately followed.

        Tombstones are not expired: entity types number in the dozens per tenant, so the
        row count is bounded by the catalog itself, and permanence is the point — an
        expiring tombstone reopens this hole for any redelivery that outlives it.

        Returns ``True`` when the tombstone was written, ``False`` when it was refused as
        stale (a newer projection already stands).
        """
        item: dict[str, Any] = {
            "PK": f"TENANT#{tenant_id}",
            "SK": f"{_ENTITY_TYPE_SK_PREFIX}{schema_id}",
            "removed": True,
            "source_schema_id": schema_id,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        stamp = _sortable_stamp(removed_at) if removed_at else None
        if stamp is None:
            logger.warning(
                "Entity-type removal carried no usable timestamp; the tombstone cannot "
                "refuse a redelivered edit",
                extra={"tenant_id": tenant_id, "schema_id": schema_id, "removed_at": removed_at},
            )
            _control().put_item(Item=item)
            return True
        item["source_updated_at"] = stamp
        try:
            _control().put_item(
                Item=item,
                ConditionExpression=(
                    Attr("source_updated_at").not_exists() | Attr("source_updated_at").lte(stamp)
                ),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            logger.info(
                "Skipped stale entity-type removal; a newer projection stands",
                extra={"tenant_id": tenant_id, "schema_id": schema_id, "removed_at": stamp},
            )
            return False
        return True

    def display_sweep_watermark(self, tenant_id: str, schema_id: str) -> str | None:
        """The stamp of the newest presentation the READ PLANE has swept for this type.

        Held as ``display_swept_at`` on the read plane's OWN ``TYPEDISPLAY#`` item — see
        that prefix's note for why it cannot be an attribute of the ENTITYTYPE# row. The
        watermark is this worker's, not ``source_updated_at``: a guard that reads the other
        consumer's stamp only holds while that consumer happens to be ahead, and the two run
        on separate queues. Keyed by ``schema_id`` directly, so this is a GetItem rather than
        the slug scan the read plane would otherwise pay for.
        """
        item = (
            _control()
            .get_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": f"{_TYPE_DISPLAY_SK_PREFIX}{schema_id}"},
                ProjectionExpression="display_swept_at",
            )
            .get("Item")
        )
        stamp = (item or {}).get("display_swept_at")
        return str(stamp) if stamp else None

    def advance_display_sweep_watermark(self, tenant_id: str, schema_id: str, stamp: str) -> bool:
        """Move the read plane's watermark forward, never backward.

        Conditional so two concurrent deliveries cannot leave the OLDER one recorded as the
        high-water mark. Advanced AFTER a sweep succeeds rather than claimed before it: a
        claim taken up front is lost work if the sweep then fails, because the SQS retry's
        own claim would be refused and the bindings would stay stale for good. Advancing
        after keeps at-least-once semantics — a redundant sweep is idempotent, a missed one
        is not.

        Creates its own item on the first sweep — it is this worker's record of work done,
        so its existence is not gated on the catalog consumer having written anything. The
        earlier form lived on the ENTITYTYPE# row and required it to exist; that also made
        it deletable by the catalog's wholesale put, which is what moved it here.
        """
        normalised = _sortable_stamp(stamp)
        if normalised is None:
            return False
        try:
            _control().update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": f"{_TYPE_DISPLAY_SK_PREFIX}{schema_id}"},
                UpdateExpression="SET display_swept_at = :stamp, source_schema_id = :sid",
                ConditionExpression=(
                    Attr("display_swept_at").not_exists() | Attr("display_swept_at").lt(normalised)
                ),
                ExpressionAttributeValues={":stamp": normalised, ":sid": schema_id},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return False
        return True

    def list_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        """List a tenant's LIVE projected entity-type rows (single partition Query).

        Withdrawn types are tombstones in this partition (see
        :meth:`remove_entity_type`) and are filtered out here rather than at each call
        site: this is the only read of the prefix, and ``get_entity_type_by_slug`` resolves
        through it, so one exclusion covers every reader and a tombstone cannot surface as
        a type with no name.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with(_ENTITY_TYPE_SK_PREFIX),
        }
        while True:
            response = _control().query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [item for item in items if not item.get("removed")]

    # -----------------------------------------------------------------
    # Relationship-type projection (catalog for GET /entities/relationship-types
    # + link-time endpoint/cardinality enforcement)
    # -----------------------------------------------------------------
    # These rows are a read projection of Schema Service ``scope=relationship``
    # types, maintained by the same schema-event consumer worker. Keyed by the
    # source schema id (so deprecate/archive, which carry only schema_id, can
    # target the row) and carrying the full contract the Entity Service enforces
    # at link time (endpoints + cardinality + reverse label).

    def upsert_relationship_type(
        self,
        tenant_id: str,
        schema_id: str,
        *,
        name: str,
        display_name: str,
        reverse_label: str = "",
        source_types: list[str] | None = None,
        target_types: list[str] | None = None,
        cardinality: str = "many_to_many",
        allow_circular: bool = False,
        endpoint_constraints: dict[str, Any] | None = None,
        hierarchy: bool = False,
        endpoint_pairs: list[dict[str, Any]] | None = None,
        ontology_refs: list[str] | None = None,
        status: str = "active",
        origin: str = "tenant",
        fields: list[dict[str, Any]] | None = None,
        major_statuses: dict[str, str] | None = None,
        majors_revision: int | None = None,
    ) -> None:
        """Create/replace a relationship-type projection row.

        ``name`` is the relationship type's stable id (the schema ``name`` slug,
        e.g. ``memberOf``) — it is the edge label used at link time and the
        ``relationshipType`` value clients pass. ``schema_id`` is the row key so
        a deprecate/archive (which carries only ``schema_id``) can target it.
        ``origin`` is ``system`` for rows in the reserved ``SYSTEM`` partition,
        else ``tenant``.

        ``endpoint_constraints`` carries the contract's kind-aware endpoint
        narrowing verbatim (``{"source": {"entity_type_id": ..., "fields":
        {...}}}``) — the link-time enforcement path reads this projection and
        never the Schema Service, so a dropped block would silently widen the
        contract to permit everything.
        else ``tenant``. ``hierarchy`` is the hierarchy-contract classification
        (target-is-parent) the context-summary ancestry walker keys on.

        ``endpoint_pairs`` is the contract's legal ``(source, target)`` pairings and the edge
        values each determines, verbatim: the enforcement copy. An empty list means the cross
        product of the two type lists.

        ``fields`` is the contract's EDGE field summary (``domain.field_summary``): what the
        link path checks an edge's values against and what the relationship-type wire
        offers the link dialog. Absent when the event carried none, which reads back as
        unknown and skips the edge-value rules.

        ``major_statuses`` is ``{str(major): "active" | "deprecated"}`` for the source block's
        resolvable majors, and ``resolvable_major`` is derived from it on every write, exactly as
        on an entity-type row. The caller carries the stored value through a republish, because
        this put replaces the row; the version-level lifecycle events change it through
        :meth:`set_relationship_type_majors`.
        """
        item: dict[str, Any] = {
            "PK": f"TENANT#{tenant_id}",
            "SK": f"{_RELATIONSHIP_TYPE_SK_PREFIX}{schema_id}",
            "relationship_type_id": name,
            "display_name": display_name,
            "reverse_label": reverse_label,
            "source_types": source_types or [],
            "target_types": target_types or [],
            "cardinality": cardinality,
            "allow_circular": allow_circular,
            "endpoint_constraints": endpoint_constraints or {},
            "hierarchy": hierarchy,
            "endpoint_pairs": list(endpoint_pairs or []),
            "ontology_refs": [str(ref) for ref in (ontology_refs or []) if ref],
            "status": status,
            "origin": origin,
            "source_schema_id": schema_id,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        if fields is not None:
            item["fields"] = fields
        if major_statuses:
            item["major_statuses"] = dict(major_statuses)
            resolvable = resolvable_major_of(major_statuses)
            if resolvable is not None:
                item["resolvable_major"] = resolvable
        if majors_revision is not None:
            item["majors_revision"] = majors_revision
        _control().put_item(Item=item)

    def remove_relationship_type(self, tenant_id: str, schema_id: str) -> None:
        """Delete a tenant relationship-type projection row by its source schema id."""
        _control().delete_item(
            Key={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{_RELATIONSHIP_TYPE_SK_PREFIX}{schema_id}",
            },
        )

    def get_relationship_type(
        self, tenant_id: str, schema_id: str, *, consistent: bool = False
    ) -> dict[str, Any] | None:
        """Fetch a single relationship-type projection row by tenant + schema id.

        ``consistent`` is for the schema-event consumer, which reads the stored
        ``major_statuses`` to carry them through a full-row put.
        """
        response = _control().get_item(
            Key={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{_RELATIONSHIP_TYPE_SK_PREFIX}{schema_id}",
            },
            ConsistentRead=consistent,
        )
        item = response.get("Item")
        return strip_dynamo_keys(item) if item else None

    def list_relationship_types(self, tenant_id: str) -> list[dict[str, Any]]:
        """List a tenant's projected relationship-type rows (single partition Query)."""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with(_RELATIONSHIP_TYPE_SK_PREFIX),
        }
        while True:
            response = _control().query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    def get_entity_type(self, tenant_id: str, schema_id: str) -> dict[str, Any] | None:
        """The ``ENTITYTYPE#{schema_id}`` row in ``tenant_id``'s partition, tombstone included.

        Strongly consistent: the schema-event consumer reads it to carry the stored
        ``major_statuses`` through a full-row put, and an eventually consistent read could
        hand it the value from before the previous event.
        """
        item = (
            _control()
            .get_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": f"{_ENTITY_TYPE_SK_PREFIX}{schema_id}"},
                ConsistentRead=True,
            )
            .get("Item")
        )
        return item or None

    def set_entity_type_majors(
        self,
        tenant_id: str,
        schema_id: str,
        major_statuses: dict[str, str],
        *,
        expected_revision: int | None,
    ) -> bool:
        """Replace a live type row's ``major_statuses`` and re-derive ``resolvable_major``.

        Optimistic on ``majors_revision``: two version events for one type that interleave
        would otherwise each write the set they read and lose the other's change. A lost race
        raises ``ConditionalCheckFailedException`` so SQS redelivers the record and it is
        re-read; a row that is absent or a tombstone is left alone and reported ``False``
        (there is no type to demote).
        """
        return self._set_type_majors(
            _ENTITY_TYPE_SK_PREFIX,
            "entity_type_id",
            self.get_entity_type,
            tenant_id,
            schema_id,
            major_statuses,
            expected_revision,
        )

    def set_relationship_type_majors(
        self,
        tenant_id: str,
        schema_id: str,
        major_statuses: dict[str, str],
        *,
        expected_revision: int | None,
    ) -> bool:
        """:meth:`set_entity_type_majors` for a ``RELTYPE#`` row, under the same revision rule."""
        return self._set_type_majors(
            _RELATIONSHIP_TYPE_SK_PREFIX,
            "relationship_type_id",
            lambda tenant, schema: self.get_relationship_type(tenant, schema, consistent=True),
            tenant_id,
            schema_id,
            major_statuses,
            expected_revision,
        )

    def _set_type_majors(
        self,
        sk_prefix: str,
        id_attribute: str,
        read_row: Any,
        tenant_id: str,
        schema_id: str,
        major_statuses: dict[str, str],
        expected_revision: int | None,
    ) -> bool:
        key = {"PK": f"TENANT#{tenant_id}", "SK": f"{sk_prefix}{schema_id}"}
        resolvable = resolvable_major_of(major_statuses)
        names = {
            "#ms": "major_statuses",
            "#rv": "majors_revision",
            "#rm": "resolvable_major",
            "#id": id_attribute,
        }
        values: dict[str, Any] = {
            ":ms": dict(major_statuses),
            ":next": (expected_revision or 0) + 1,
        }
        sets = ["#ms = :ms", "#rv = :next"]
        if resolvable is not None:
            sets.append("#rm = :rm")
            values[":rm"] = resolvable
        expression = "SET " + ", ".join(sets) + ("" if resolvable is not None else " REMOVE #rm")
        condition = "attribute_exists(#id) AND attribute_not_exists(removed) AND "
        if expected_revision is None:
            condition += "attribute_not_exists(#rv)"
        else:
            condition += "#rv = :rev"
            values[":rev"] = expected_revision
        try:
            _control().update_item(
                Key=key,
                UpdateExpression=expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            current = read_row(tenant_id, schema_id)
            if not current or current.get("removed") or not current.get(id_attribute):
                return False
            raise
        return True

    def get_entity_type_by_slug(self, tenant_id: str, slug: str) -> dict[str, Any] | None:
        """Resolve an entity-type projection row by its stable slug.

        Catalog rows are keyed by ``schema_id`` (SK=ENTITYTYPE#{schemaId}) but
        entities carry the type *slug* (``entity_type_id``), so this scans the
        tenant's projected types for a slug match and falls back to the shared
        ``SYSTEM`` partition (platform-owned types like ``person`` live there).
        Used by the read-plane projection worker to resolve presentation
        bindings; a miss returns ``None`` (defaults apply downstream).
        """
        for partition in entity_type_partition_order(tenant_id):
            for row in self.list_entity_types(partition):
                if row.get("entity_type_id") == slug:
                    return strip_dynamo_keys(row)
        return None

    # -----------------------------------------------------------------
    # Relationship instances
    #
    # One ``REL#{relationshipId}`` row in EACH endpoint partition (an asset
    # endpoint's copy lives in the asset partition). ``direction`` says which
    # side this copy is: ``outgoing`` on the source, ``incoming`` on the target,
    # ``self`` for the single row of a self-link. Every copy carries the full
    # link (source/target ids and types, type, metadata, provenance), so either
    # endpoint can read or delete it with one GetItem.
    # -----------------------------------------------------------------

    @staticmethod
    def _direction_rows(link: dict[str, Any]) -> list[dict[str, Any]]:
        tenant_id = link["tenant_id"]
        sk = ek.rel_sk(link["relationship_id"])
        source_pk = _endpoint_pk(tenant_id, link["source_id"], link["source_type"])
        target_pk = _endpoint_pk(tenant_id, link["target_id"], link["target_type"])
        if source_pk == target_pk:
            return [{"PK": source_pk, "SK": sk, "direction": "self", **link}]
        return [
            {"PK": source_pk, "SK": sk, "direction": "outgoing", **link},
            {"PK": target_pk, "SK": sk, "direction": "incoming", **link},
        ]

    def get_relationship(
        self, tenant_id: str, entity_id: str, relationship_id: str
    ) -> dict[str, Any] | None:
        """One endpoint's copy of a link, read from *entity_id*'s partition.

        ``entity_id`` may be either endpoint; a link the entity is not part of is
        simply absent from its partition, which is the membership proof the DELETE
        route relies on.
        """
        response = _table().get_item(
            Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.rel_sk(relationship_id)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _strip(item) if item else None

    def get_asset_relationship(
        self, tenant_id: str, asset_id: str, relationship_id: str
    ) -> dict[str, Any] | None:
        """The asset's copy of an asset-to-entity link, from the asset partition."""
        response = _table().get_item(
            Key={"PK": ek.asset_pk(tenant_id, asset_id), "SK": ek.rel_sk(relationship_id)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _strip(item) if item else None

    def _partition_relationships(self, pk: str) -> list[dict[str, Any]]:
        rows = _query_all(
            _table(),
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(ek.REL),
            ConsistentRead=True,
        )
        return [_strip(r) for r in rows]

    # -- derived depictions ---------------------------------------------------------

    def get_depiction_pair(
        self, tenant_id: str, location_id: str, narrative_location_id: str
    ) -> dict[str, Any] | None:
        """The derivation's record for one (location, narrative-location) pair, if any."""
        response = _control().get_item(
            Key={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{_DEPICTION_PAIR_SK_PREFIX}{location_id}#{narrative_location_id}",
            },
        )
        item = response.get("Item")
        return strip_dynamo_keys(item) if item else None

    def put_depiction_pair(
        self,
        tenant_id: str,
        location_id: str,
        narrative_location_id: str,
        *,
        relationship_id: str | None,
        metadata: dict[str, Any],
        shadowed_by: str | None = None,
    ) -> None:
        """Record which derived edge stands for the pair (``None`` when a hand-made edge
        with the same identity already does; ``shadowed_by`` names it)."""
        item: dict[str, Any] = {
            "PK": f"TENANT#{tenant_id}",
            "SK": f"{_DEPICTION_PAIR_SK_PREFIX}{location_id}#{narrative_location_id}",
            "tenant_id": tenant_id,
            "location_id": location_id,
            "narrative_location_id": narrative_location_id,
            "metadata": metadata,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        if relationship_id:
            item["relationship_id"] = relationship_id
        if shadowed_by:
            item["shadowed_by"] = shadowed_by
        _control().put_item(Item=item)

    def delete_depiction_pair(
        self, tenant_id: str, location_id: str, narrative_location_id: str
    ) -> None:
        """Forget a pair no production scene connects any more."""
        _control().delete_item(
            Key={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{_DEPICTION_PAIR_SK_PREFIX}{location_id}#{narrative_location_id}",
            },
        )

    def list_asset_relationships(self, tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
        """An asset's copies of its asset-to-entity links — one query on its partition."""
        return self._partition_relationships(ek.asset_pk(tenant_id, asset_id))

    def list_outgoing_relationships(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Links where *entity_id* is the source (self-links included)."""
        return [
            r
            for r in self._partition_relationships(ek.entity_pk(tenant_id, entity_id))
            if r.get("direction") in ("outgoing", "self")
        ]

    def list_incoming_relationships(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Links where *entity_id* is the target (self-links included)."""
        return [
            r
            for r in self._partition_relationships(ek.entity_pk(tenant_id, entity_id))
            if r.get("direction") in ("incoming", "self")
        ]

    def list_relationships(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Every link involving an entity, one row per link."""
        return self._partition_relationships(ek.entity_pk(tenant_id, entity_id))

    def count_relationships_of_type(
        self,
        tenant_id: str,
        entity_id: str,
        relationship_type: str,
        *,
        as_source: bool,
    ) -> int:
        """Count an entity's links of one type in one role (link-time cardinality).

        A strongly consistent query of the actual rows, never a counter.
        """
        directions = ("outgoing", "self") if as_source else ("incoming", "self")
        count = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.REL),
            "FilterExpression": Attr("relationship_type").eq(relationship_type)
            & Attr("direction").is_in(list(directions)),
            "Select": "COUNT",
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            count += response.get("Count", 0)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return count
            kwargs["ExclusiveStartKey"] = last_key

    def create_relationship(
        self,
        tenant_id: str,
        *,
        relationship_id: str,
        relationship_type: str,
        source_id: str,
        source_type: str,
        target_id: str,
        target_type: str,
        metadata: dict[str, Any] | None,
        ctx: ActivityContext,
        provenance: dict | None = None,
        if_absent: bool = False,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Write both endpoint copies of a link plus Activity; return the source-side row.

        One transaction: the two copies (one for a self-link), a lifecycle check on
        each entity endpoint, and an Activity row on each entity endpoint — primary
        on the source entity, or on the target when the source is an asset.

        With ``if_absent=True`` an existing link returns ``None`` (convergence:
        callers pass a derived id, so "exists" means "this link already exists").

        Raises:
            EntityWriteError: an entity endpoint is missing, trashed, purging or merged.
        """
        link = {
            "tenant_id": tenant_id,
            "relationship_id": relationship_id,
            "relationship_type": relationship_type,
            "source_id": source_id,
            "source_type": source_type,
            "target_id": target_id,
            "target_type": target_type,
            "metadata": metadata or {},
            "created_at": ctx.occurred_at,
            "created_by": ctx.actor_id,
            "provenance": provenance or ctx.stamp,
        }
        rows = self._direction_rows(link)
        write = EntityWrite(tenant_id, ctx)
        for row in rows:
            write.put(row, condition="attribute_not_exists(PK)", label="relationship-exists")
        self._link_activity(
            write, link, "relationship.added", mode=LIVE, events=_events(event_for, link)
        )
        try:
            write.commit()
        except ConditionFailed as exc:
            if if_absent and exc.label == "relationship-exists":
                return None
            if exc.label == "relationship-exists":
                raise ConflictError(f"relationship '{relationship_id}' already exists") from exc
            raise
        return _strip(rows[0])

    def update_relationship_metadata(
        self,
        tenant_id: str,
        *,
        link: dict[str, Any],
        metadata: dict[str, Any],
        updated_by: str,
    ) -> dict[str, Any] | None:
        """Rewrite an existing link's metadata in place on both endpoint copies.

        Used only for open-identity links (``positionIdentity: "open"``), whose id
        does not cover ``endTime`` or ``live``, so a later write with a moved end
        addresses the same row. The caller has
        already derived the same id from the new metadata, so the identity fields
        are equal by construction and only description changes.

        ``link`` is either endpoint's copy (every copy carries the full link). One
        ``TransactWriteItems`` updates each copy, conditioned on existing. It writes
        no Activity row: a live link's end moves with every window, and the link's
        added and removed Activity already describe it. Returns the source-side row
        as updated, or ``None`` when the link no longer exists (deleted concurrently).
        """
        now = datetime.now(UTC).isoformat()
        # The keys are the caller's tenant's, never whatever tenant the row names.
        identity = {
            "tenant_id": tenant_id,
            **{
                k: link[k]
                for k in (
                    "relationship_id",
                    "relationship_type",
                    "source_id",
                    "source_type",
                    "target_id",
                    "target_type",
                )
            },
        }
        values = _marshal({":m": metadata or {}, ":u": now, ":b": updated_by or ""})
        rows = self._direction_rows(identity)
        updates = [
            {
                "Update": {
                    "TableName": ek.data_table_name(),
                    "Key": _marshal({"PK": row["PK"], "SK": row["SK"]}),
                    "UpdateExpression": "SET #m = :m, #ua = :u, #ub = :b",
                    "ConditionExpression": "attribute_exists(PK)",
                    "ExpressionAttributeNames": {
                        "#m": "metadata",
                        "#ua": "updated_at",
                        "#ub": "updated_by",
                    },
                    "ExpressionAttributeValues": values,
                }
            }
            for row in rows
        ]
        try:
            _client().transact_write_items(TransactItems=updates)
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons") or []
            if any((reason or {}).get("Code") == "ConditionalCheckFailed" for reason in reasons):
                return None
            raise
        source_row = {k: v for k, v in rows[0].items() if k not in ("PK", "SK")}
        return {
            **{k: v for k, v in link.items() if k != "direction"},
            **source_row,
            "metadata": metadata or {},
            "updated_at": now,
            "updated_by": updated_by or "",
        }

    @staticmethod
    def _link_activity(
        write: EntityWrite,
        link: dict[str, Any],
        kind: str,
        *,
        mode: str,
        events: list[Any] | None = None,
        silent: frozenset[str] = frozenset(),
    ) -> None:
        """Lifecycle checks and Activity for each entity endpoint of a link.

        Entities in *silent* get the check but no Activity (an entity being purged:
        its history is being deleted, so a row there would only be indexed and then
        removed).
        """
        endpoints = [
            (link[f"{role}_id"], role)
            for role in ("source", "target")
            if link[f"{role}_type"] != _ASSET_ENDPOINT_TYPE
        ]
        details = {
            "relationshipId": link["relationship_id"],
            "relationshipType": link["relationship_type"],
        }
        seen: set[str] = set()
        for entity_id, role in endpoints:
            write.check(entity_id, mode)
            if entity_id in seen or entity_id in silent:
                continue
            # The first endpoint that records Activity is primary and carries the
            # events: when the source is silent (being purged), the surviving target
            # must publish, or the link's removal never reaches the indexes.
            primary = not seen
            seen.add(entity_id)
            other_role = "target" if role == "source" else "source"
            other_type = link[f"{other_role}_type"]
            write.activity(
                entity_id,
                kind,
                role=ROLE_PRIMARY if primary else ROLE_MIRROR,
                events=events if primary else None,
                related=[
                    {
                        "kind": "asset" if other_type == _ASSET_ENDPOINT_TYPE else "entity",
                        "id": link[f"{other_role}_id"],
                        "role": other_role,
                    }
                ],
                details=details,
            )

    def _delete_link(
        self,
        tenant_id: str,
        row: dict[str, Any],
        ctx: ActivityContext,
        event_for: EventsFor | None = None,
        *,
        purging: str | None = None,
        allow_merged: bool = False,
    ) -> None:
        link = {
            k: row[k]
            for k in (
                "tenant_id",
                "relationship_id",
                "relationship_type",
                "source_id",
                "source_type",
                "target_id",
                "target_type",
            )
        }
        write = EntityWrite(tenant_id, ctx)
        for copy in self._direction_rows(link):
            write.delete(
                {"PK": copy["PK"], "SK": copy["SK"]},
                condition="attribute_exists(PK)",
                label="relationship-missing",
            )
        self._link_activity(
            write,
            link,
            "relationship.removed",
            # A purge removes links whatever state the other endpoint is in.
            mode=ANY if purging else (NOT_PURGING if allow_merged else REMOVABLE),
            events=_events(event_for, row),
            silent=frozenset({purging}) if purging else frozenset(),
        )
        write.commit()

    def delete_relationship(
        self,
        tenant_id: str,
        entity_id: str,
        relationship_id: str,
        *,
        ctx: ActivityContext,
        event_for: EventsFor | None = None,
        purging: bool = False,
        allow_merged: bool = False,
    ) -> dict[str, Any] | None:
        """Delete a link from either entity endpoint; return the deleted row.

        ``allow_merged=True`` also accepts an endpoint that is a merged loser (still
        never one being purged): splitting a person re-points links a merge left on
        the entity it absorbed.

        ``purging=True`` is the purge saga's cleanup of *entity_id*: any endpoint
        state is accepted and only the surviving endpoint records Activity.

        Reads *entity_id*'s copy (proving membership), then deletes both copies and
        records Activity on each entity endpoint in one transaction. An endpoint in
        Trash is allowed. ``None`` if *entity_id* has no such link, including when a
        concurrent delete won.
        """
        row = self.get_relationship(tenant_id, entity_id, relationship_id)
        if row is None:
            return None
        try:
            self._delete_link(
                tenant_id,
                row,
                ctx,
                event_for,
                purging=entity_id if purging else None,
                allow_merged=allow_merged,
            )
        except ConditionFailed as exc:
            if exc.label == "relationship-missing":
                return None
            raise
        return row

    def delete_asset_relationship(
        self,
        tenant_id: str,
        asset_id: str,
        relationship_id: str,
        *,
        ctx: ActivityContext,
        event_for: EventsFor | None = None,
    ) -> dict[str, Any] | None:
        """Delete an asset-to-entity link from the asset side; return the deleted row."""
        row = self.get_asset_relationship(tenant_id, asset_id, relationship_id)
        if row is None:
            return None
        try:
            self._delete_link(tenant_id, row, ctx, event_for)
        except ConditionFailed as exc:
            if exc.label == "relationship-missing":
                return None
            raise
        return row

    def scan_relationships(
        self,
        tenant_id: str,
        *,
        limit: int = 500,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Page every link in a tenant exactly once — the read-plane rebuild feed.

        Walks entities through ``GSI_ENTITY_ENUM`` and emits each link from the
        partition that owns it: the source copy of an entity-sourced link (or the
        single self row), and the entity-side copy of an asset-sourced link. Every
        read is a bounded per-partition query; no table scan. ``limit`` bounds the
        number of entities visited per page.
        """
        ids, next_cursor = self.enumerate_entity_ids(
            tenant_id, cursor=cursor, limit=max(1, limit // 10)
        )
        out: list[dict[str, Any]] = []
        for entity_id in ids:
            for row in self._partition_relationships(ek.entity_pk(tenant_id, entity_id)):
                direction = row.get("direction")
                if direction in ("outgoing", "self") or (
                    direction == "incoming" and row.get("source_type") == _ASSET_ENDPOINT_TYPE
                ):
                    out.append(row)
        return out, next_cursor

    # -----------------------------------------------------------------
    # Primary asset (entity cards / key-art fallback)
    # -----------------------------------------------------------------
    # ``primary_asset_id`` lives on ``CORE``. Both automatic writers are
    # conditional on what they read, so the lifecycle never clobbers a human choice.

    def _set_primary(
        self,
        tenant_id: str,
        entity_id: str,
        decide: Callable[[dict[str, Any]], bool],
        new_asset_id: str | None,
        ctx: ActivityContext,
    ) -> bool:
        def plan(before: dict[str, Any]) -> tuple[dict[str, Any], list[str]] | None:
            if not decide(before):
                return None
            # Automation never PICKS a primary for a human-chosen type (a person): an
            # absent slot stays absent, and a vanished choice clears rather than
            # promoting an asset nobody chose. See `domain/primary_asset.py`.
            if primary_is_human_chosen(before.get("entity_type_id")):
                if not before.get("primary_asset_id"):
                    return None
                return {}, ["primary_asset_id"]
            if new_asset_id is None:
                return {}, ["primary_asset_id"]
            return {"primary_asset_id": new_asset_id}, []

        try:
            before, after = self._write_core(
                tenant_id,
                entity_id,
                plan,
                ctx=ctx,
                kind="entity.primary_asset_changed",
                related=[{"kind": "asset", "id": new_asset_id, "role": "primary"}]
                if new_asset_id
                else None,
            )
        except EntityWriteError as exc:
            # The automatic lifecycle never fails a link over an entity that left.
            if exc.code in (NOT_FOUND, ENTITY_TRASHED, ENTITY_PURGING, ENTITY_MERGED):
                return False
            raise
        return before is not None and after is not None

    def set_primary_asset_if_absent(
        self, tenant_id: str, entity_id: str, asset_id: str, *, ctx: ActivityContext
    ) -> bool:
        """Assign ``primary_asset_id`` only when none is set. True on assignment."""
        return self._set_primary(
            tenant_id, entity_id, lambda b: not b.get("primary_asset_id"), asset_id, ctx
        )

    def repoint_primary_asset(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        expected_asset_id: str,
        new_asset_id: str | None,
        ctx: ActivityContext,
    ) -> bool:
        """Replace (or clear) the primary, only while it still names ``expected``."""
        return self._set_primary(
            tenant_id,
            entity_id,
            lambda b: b.get("primary_asset_id") == expected_asset_id,
            new_asset_id,
            ctx,
        )

    # -----------------------------------------------------------------
    # Asset predicate-field set (ASSETPRED#v1)
    # -----------------------------------------------------------------
    # One per-tenant row caching the asset-family ``filterable=true`` field
    # set (from the Schema Service capabilities surface). The read-plane
    # worker refreshes it on SchemaVersionPublished scope=asset and the
    # asset-link doc builder intersects it against the assets-0001 document.
    # SK prefix "ASSETPRED#" is disjoint from every other control-table prefix.

    _ASSET_PREDICATES_SK = "ASSETPRED#v1"

    def get_asset_predicate_fields(self, tenant_id: str) -> dict[str, Any] | None:
        """Fetch the tenant's asset predicate-field set row, or ``None``."""
        response = _control().get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": self._ASSET_PREDICATES_SK},
        )
        item = response.get("Item")
        return strip_dynamo_keys(item) if item else None

    def upsert_asset_predicate_fields(
        self, tenant_id: str, *, fields: list[str], source: str
    ) -> None:
        """Create/replace the tenant's asset predicate-field set row.

        ``source`` records provenance: ``"capabilities"`` (authoritative
        cold-path read) or ``"default"`` (seeder-derived platform fallback).
        """
        _control().put_item(
            Item={
                "PK": f"TENANT#{tenant_id}",
                "SK": self._ASSET_PREDICATES_SK,
                "tenant_id": tenant_id,
                "fields": list(fields),
                "source": source,
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )

    # -----------------------------------------------------------------
    # Workflow-existence projection
    # -----------------------------------------------------------------
    # A local projection of `media-lake.pipelines` lifecycle events, so a
    # consumer can answer a question about workflows without reaching into
    # another domain's table or making a synchronous cross-service call:
    # the context summary's per-slot deletion evidence and the drift plane's
    # missing-workflow flag, both of which read the TOMBSTONE family.
    #
    # It said "three consumers" and named the semantic validator's
    # ENTITYVIEW-027 rule and the context summary's `runWorkflow` action. Neither
    # was true. The validator decides its silence in code and reads no table at
    # all (asserted by `test_it_needs_no_table_read_to_answer`), and
    # `runWorkflow` was removed once the header menu change had deleted its last reader.
    #
    # TWO SK FAMILIES, three states. An event-fed projection with no backfill
    # cannot know the whole set, so it does not claim to: a `WORKFLOW#` row
    # means the workflow exists, a `WORKFLOWGONE#` tombstone means it was
    # deleted, and neither means we have never heard of it and may conclude
    # NOTHING. See `domain/workflow_projection.py` for why an earlier
    # completeness marker was removed rather than fixed.
    #
    # Two families rather than a `deleted` flag on one row because the reads
    # differ in shape: a tombstone lookup is a keyed BatchGet over ids an author
    # bound, while "is there any live workflow" had to be Limit-bounded — and a
    # DynamoDB FilterExpression applies AFTER the limit, so a flag on a shared
    # prefix could not answer that cheaply. The Limit-bounded read is gone with
    # `runWorkflow`; the split is retained because the writer still maintains
    # both families and the LIVE row carries the name and `deployed` state the
    # drift plane reports.

    _WORKFLOW_SK_PREFIX = "WORKFLOW#"
    _WORKFLOW_TOMBSTONE_SK_PREFIX = "WORKFLOWGONE#"

    #: DynamoDB's `BatchGetItem` ceiling — 100 keys per request.
    _BATCH_GET_LIMIT = 100

    def workflow_tombstones(
        self, tenant_id: str, workflow_ids: Iterable[str]
    ) -> list[dict[str, Any]]:
        """Tombstone ROWS for the given ids — the ones we KNOW were deleted.

        Named for what it returns, not for what a caller does with it: the domain's
        ``deleted_workflow_ids`` turns these rows into an id set, and giving both the same
        name would put a function that returns rows and a function that returns ids one
        import apart.

        BATCHED, not looped, and that matters because of who calls it. This is on the
        context summary's page-open path (the action-slot evaluation), so the first
        implementation — a ``get_item`` per id in a Python ``for`` — made every entity page
        open cost one sequential round trip per DISTINCT bound workflow id. The cost is now
        bounded by what an AUTHOR bound rather than by what the TENANT built, which is the
        same rule the removed ``has_any_live_workflow`` reached from the other direction
        with its ``Limit=1``.

        Still point reads rather than a query over the tombstone prefix. Tombstones
        accumulate for the lifetime of the deployment (every pipeline ever deleted leaves
        one), so listing them would grow without bound while the question is always about
        the handful of ids one view's action slots bind.

        ``UnprocessedKeys`` is retried, bounded. A partial answer here is not a soundness
        failure — the caller treats absent evidence as "not deleted", which is its documented
        posture — but a silently short answer would make a deleted workflow's slot reappear
        intermittently, which is worse than either consistent outcome.
        """
        keys = [
            {"PK": f"TENANT#{tenant_id}", "SK": f"{self._WORKFLOW_TOMBSTONE_SK_PREFIX}{wid}"}
            for wid in dict.fromkeys(wid for wid in workflow_ids if wid)
        ]

        # No `if not keys: return []` guard. `range(0, 0, N)` is empty, so the loop below
        # already issues nothing for an empty set — and a guard whose removal no test can
        # detect is dead code that reads like a safeguard. The mutation pass found it.
        table_name = ek.control_table_name()
        resource = _control().meta.client
        rows: list[dict[str, Any]] = []

        for start in range(0, len(keys), self._BATCH_GET_LIMIT):
            pending: Any = {table_name: {"Keys": keys[start : start + self._BATCH_GET_LIMIT]}}
            # Bounded retries on UnprocessedKeys. Three, not "until empty": this runs on a
            # page open behind an API Gateway timeout, and an unbounded loop against a
            # throttled table would turn a degraded read into a failed page.
            for _ in range(3):
                response = resource.batch_get_item(RequestItems=pending)
                rows.extend(
                    strip_dynamo_keys(item)
                    for item in (response.get("Responses") or {}).get(table_name, [])
                )
                pending = response.get("UnprocessedKeys") or {}
                if not pending.get(table_name):
                    break
        return rows

    def upsert_workflow(self, tenant_id: str, attributes: dict[str, Any]) -> None:
        """Merge one workflow row's known attributes, and clear any tombstone.

        An UPDATE rather than a put, and that is the whole point: pipeline events
        arrive out of order and each one knows different things. ``PipelineUpdated``
        carries no name and says nothing about deployment; ``PipelineDeployed``
        carries both. A put would let a later, less informative event erase
        ``deployed: true`` — silently un-deploying a live workflow in the
        projection — so only the keys the event actually stated are written.

        The tombstone delete is what keeps the three states mutually exclusive.
        An id can be reused (a pipeline deleted and re-created under the same id,
        or a delete event that overtakes a create), and a row that was both live
        and tombstoned would let the drift plane flag a workflow that exists.
        Existence is the newer fact here, so it wins.
        """
        workflow_id = str(attributes.get("workflow_id") or "")
        if not workflow_id:
            return
        names = {f"#a{i}": key for i, key in enumerate(sorted(attributes))}
        values = {f":a{i}": attributes[key] for i, key in enumerate(sorted(attributes))}
        sets = ", ".join(f"{n} = {v}" for n, v in zip(names, values, strict=True))
        _control().update_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"{self._WORKFLOW_SK_PREFIX}{workflow_id}"},
            UpdateExpression=f"SET {sets}",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        _control().delete_item(
            Key={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{self._WORKFLOW_TOMBSTONE_SK_PREFIX}{workflow_id}",
            }
        )

    def tombstone_workflow(self, tenant_id: str, workflow_id: str, *, now: str) -> None:
        """Record that a workflow was DELETED: drop the live row, write the tombstone.

        The tombstone is the positive evidence the drift plane needs. Deleting
        the live row alone would leave the projection unable to tell "deleted"
        from "never seen", which is the difference between flagging a broken
        action slot and flagging every workflow that predates this worker.

        Both writes are id-keyed and unconditional, so a repeat delivery of the
        same ``PipelineDeleted`` is a no-op.
        """
        _control().delete_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"{self._WORKFLOW_SK_PREFIX}{workflow_id}"}
        )
        _control().put_item(
            Item={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"{self._WORKFLOW_TOMBSTONE_SK_PREFIX}{workflow_id}",
                "tenant_id": tenant_id,
                "workflow_id": workflow_id,
                "deleted_at": now,
            }
        )
