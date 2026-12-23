"""The shared reconcile, rebuild and replay helpers, and the capacity guard.

The three reconcilers (``assets``, ``entities``, ``vectors``) own their rows, their
schema or route reads and their events. What they share is here:

* the ``CONTENTINDEX`` row and path states;
* the capacity guard, called only by the create step;
* step 2, create the index if its write alias is missing; step 5, apply additions one
  namespace at a time with a token held and read each back; step 6, the scoped
  backfill; step 7, task status (through ``content_indexes``);
* the rebuild to ``r{n+1}``, tenant erasure of the OpenSearch side, and the pacing of a
  tenant replay.

Every OpenSearch call that names a family goes through ``content_indexes``. The client
is a parameter, so this module imports no AWS or OpenSearch package. Client errors are
recognised by their OpenSearch error type, as the rest of the repo does, and anything
not recognised propagates, so the FIFO message is retried.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Protocol

from aws_lambda_powertools import Logger

from shared_utilities import content_indexes
from shared_utilities.content_indexes import AliasRole, DocumentKind
from shared_utilities.content_mapping import (
    METADATA,
    Derivation,
    Family,
    count_mapped_fields,
    mapping_path,
)
from shared_utilities.exceptions import MediaLakeError
from shared_utilities.time_utils import from_iso, to_iso

#: ``child=True`` so a reconciler's own Powertools configuration (service name, level,
#: correlation id) applies rather than this module creating a second root logger.
logger = Logger(child=True)

__all__ = [
    "AUTO_EXPAND_REPLICAS",
    "BACKFILL_ERROR_LIMIT",
    "BACKFILL_FAILED_AFTER",
    "BACKFILL_REQUESTS_PER_SECOND",
    "BACKFILL_SCOPE_FIELD",
    "BACKFILL_WINDOW",
    "CAPACITY_MARGIN",
    "CREATE_TRIGGERS",
    "ERASURE_ACK_TRIGGER",
    "ERASURE_OWNERS",
    "MAX_EVENT_DETAIL_BYTES",
    "PRIMARIES_PER_INDEX",
    "RECONCILE_LOOP_LIMIT",
    "SHARDS_PER_HEAP_GIB",
    "SWEEP_MODE",
    "TOMBSTONE_TRIGGERS",
    "BackfilledScope",
    "Capacity",
    "CatalogRead",
    "ContentIndexRow",
    "EnsureOutcome",
    "EnsureResult",
    "EraseResult",
    "IndexState",
    "MappingReadBackError",
    "NamespaceOutcome",
    "ParkOutcome",
    "PathState",
    "ReconcileMessage",
    "ReconcileResult",
    "RowConflictError",
    "RowStore",
    "TenantIndexError",
    "abandon_rebuild",
    "apply_additions",
    "backfill",
    "backfilled_documents",
    "begin_rebuild",
    "capacity_from_readings",
    "ensure_index",
    "erase_indexes",
    "erase_tenant",
    "finish_rebuild",
    "is_index_not_found",
    "park_outcome",
    "read_capacity",
    "reconcile",
    "reindex_kinds",
    "replay",
    "row_partition",
    "tombstone_tenant",
    "unmapped_paths",
]


class TenantIndexError(MediaLakeError):
    """A reconcile step cannot complete; the run fails and its FIFO message is retried."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="TENANT_INDEX", status_code=500)


class MappingReadBackError(TenantIndexError):
    """``PUT _mapping`` was accepted, but reading it back does not show every path."""


# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------


class IndexState(StrEnum):
    """The ``state`` of a ``CONTENTINDEX#{family}#{tenant}`` row."""

    PROVISIONING = "provisioning"
    PENDING_SCHEMAS = "pending-schemas"
    ACTIVE = "active"
    REFUSED_CAPACITY = "refused-capacity"
    #: Permanent: tenant deletion was requested.
    TOMBSTONED = "tombstoned"


class PathState(StrEnum):
    """A path's state in the row's ``paths``. ``retired`` is for vector fields and indexes."""

    PENDING = "pending"
    BACKFILLING = "backfilling"
    READY = "ready"
    RETIRED = "retired"


# ---------------------------------------------------------------------------
# The capacity guard
# ---------------------------------------------------------------------------

#: Every per-tenant index's replica setting: a replica is never placed on a single
#: node, so ``r`` is 0 there and 1 on two or more data nodes.
AUTO_EXPAND_REPLICAS = "0-1"

#: Every family index has one primary.
PRIMARIES_PER_INDEX = 1

#: The 10% margin of the capacity statement.
CAPACITY_MARGIN = 0.9

#: The heap rule of the shard limit: 100 shards per GiB of data-node heap. The
#: ``cluster.max_shards_per_node`` term of the limit still caps it at the engine's own
#: ceiling (1000 per data node by default), so a large heap never lifts the limit past it.
SHARDS_PER_HEAP_GIB = 100

_MAX_SHARDS_SETTING = "cluster.max_shards_per_node"
_GIB = 1024**3
#: The ``_cluster/health`` counts that mean "this shard occupies a slot on a node".
#: ``unassigned_shards`` is deliberately absent: an unassigned shard holds no slot, so
#: counting it would refuse a create the cluster can actually place.
_ASSIGNED_SHARD_KEYS: tuple[str, ...] = (
    "active_shards",
    "relocating_shards",
    "initializing_shards",
)


@dataclass(frozen=True)
class Capacity:
    """The cluster's shard capacity as the guard reads it.

    Attributes:
        max_shards_per_node: ``cluster.max_shards_per_node``, the hard per-node limit.
        data_nodes: The data nodes in node stats.
        heap_bytes: Their total maximum heap.
        assigned_shards: Every shard in the cluster that is not UNASSIGNED. It already
            includes the fixed load, so the guard never subtracts F.
    """

    max_shards_per_node: int
    data_nodes: int
    heap_bytes: int
    assigned_shards: int

    @property
    def replicas(self) -> int:
        """The effective replica count ``r`` under ``auto_expand_replicas: "0-1"``."""
        return 1 if self.data_nodes > 1 else 0

    @property
    def new_index_shards(self) -> int:
        """The shards of the index about to be created: 1 x (1 + r)."""
        return PRIMARIES_PER_INDEX * (1 + self.replicas)

    @property
    def shard_limit(self) -> float:
        """L = min(max_shards_per_node x data nodes, 100 x data-node heap in GiB)."""
        return min(
            float(self.max_shards_per_node * self.data_nodes),
            SHARDS_PER_HEAP_GIB * self.heap_bytes / _GIB,
        )

    def describe(self) -> str:
        """The numbers the guard decided on, for the row's error and the logs."""
        return (
            f"{self.assigned_shards} shards assigned + {self.new_index_shards} new, "
            f"limit {self.shard_limit:g} x {CAPACITY_MARGIN:g} "
            f"({self.data_nodes} data nodes, {self.heap_bytes / _GIB:.2f} GiB heap, "
            f"{_MAX_SHARDS_SETTING} {self.max_shards_per_node})"
        )

    @property
    def allows_new_index(self) -> bool:
        """False when the assigned shards plus the new index would exceed 0.9 x L."""
        return self.assigned_shards + self.new_index_shards <= CAPACITY_MARGIN * self.shard_limit


def capacity_from_readings(
    cluster_settings: Mapping[str, Any],
    node_stats: Mapping[str, Any],
    cluster_health: Mapping[str, Any],
) -> Capacity:
    """The :class:`Capacity` in three cluster reads.

    Args:
        cluster_settings: ``GET _cluster/settings?include_defaults=true&flat_settings=true``.
            A transient value wins over a persistent one, which wins over the default.
        node_stats: ``GET _nodes/stats/jvm``. Nodes whose roles include ``data`` count.
        cluster_health: ``GET _cluster/health``. Assigned shards are the active, relocating
            and initializing counts; ``unassigned_shards`` never counts.

    Raises:
        TenantIndexError: the per-node limit, a data node's heap or a shard count is
            missing, so the guard cannot decide and refuses to guess.

    Why ``_cluster/health`` and not ``_cat/shards``: all three reads here are
    CLUSTER-level, so the reconcile role needs no index permission to run the guard.
    ``_cat/shards`` names no index, so on this engine the security plugin evaluates
    ``indices:monitor/stats`` against ``*`` — the guard would have had to hold a
    monitor grant on every index in the domain, including other domains' indexes, to
    count its own shards. ``_cluster/health`` reports the same three assigned states as
    a row-by-row count of ``_cat/shards?h=state`` and is O(1) rather than a stats
    fan-out over every index.
    """
    limit = None
    for section in ("transient", "persistent", "defaults"):
        value = (cluster_settings.get(section) or {}).get(_MAX_SHARDS_SETTING)
        if value is not None:
            limit = value
            break
    if limit is None:
        raise TenantIndexError(f"{_MAX_SHARDS_SETTING} is missing from the cluster settings.")

    data_nodes = 0
    heap = 0
    for node_id, node in (node_stats.get("nodes") or {}).items():
        if "data" not in (node.get("roles") or ()):
            continue
        node_heap = ((node.get("jvm") or {}).get("mem") or {}).get("heap_max_in_bytes")
        if node_heap is None:
            raise TenantIndexError(f"Data node {node_id} reports no maximum heap.")
        data_nodes += 1
        heap += int(node_heap)

    assigned = 0
    for key in _ASSIGNED_SHARD_KEYS:
        value = cluster_health.get(key)
        if value is None:
            raise TenantIndexError(f"Cluster health carried no {key}.")
        assigned += int(value)
    return Capacity(int(limit), data_nodes, heap, assigned)


def read_capacity(client: Any) -> Capacity:
    """Read the cluster's capacity: settings with defaults, node stats and cluster health.

    Three cluster-level calls, all covered by ``cluster_monitor``; see
    :func:`capacity_from_readings` on why none of them names an index.
    """
    return capacity_from_readings(
        client.cluster.get_settings(include_defaults=True, flat_settings=True),
        client.nodes.stats(metric="jvm"),
        client.cluster.health(),
    )


# ---------------------------------------------------------------------------
# Create the index if its write alias is missing
# ---------------------------------------------------------------------------


def _error_text(exc: BaseException) -> str:
    return f"{getattr(exc, 'error', '') or ''} {getattr(exc, 'info', '') or ''} {exc}"


def _is_not_found(exc: BaseException) -> bool:
    if getattr(exc, "status_code", None) == 404:
        return True
    text = _error_text(exc)
    return "index_not_found" in text or "aliases_not_found" in text


class EnsureOutcome(StrEnum):
    """What the create step found or did."""

    CREATED = "created"
    #: The write alias exists, or another run created the index first.
    EXISTS = "exists"
    #: The capacity guard refused; set ``refused-capacity`` and raise the alarm.
    REFUSED_CAPACITY = "refused-capacity"


@dataclass(frozen=True)
class EnsureResult:
    """The create step's outcome, and the capacity it read when it ran the guard."""

    outcome: EnsureOutcome
    capacity: Capacity | None = None


def ensure_index(
    client: Any, family: Family | str, tenant: str, body: Mapping[str, Any]
) -> EnsureResult:
    """Create ``{family}_{t}_r001`` with every alias if the write alias is missing.

    ``body`` is the owner's settings and baseline mappings; no schema is read first, so
    the index exists even while the schema API is down. The capacity guard runs only
    here. ``resource_already_exists_exception`` means another run won.
    """
    if content_indexes.alias_exists(client, family, tenant, AliasRole.WRITE):
        return EnsureResult(EnsureOutcome.EXISTS)
    capacity = read_capacity(client)
    if not capacity.allows_new_index:
        return EnsureResult(EnsureOutcome.REFUSED_CAPACITY, capacity)
    try:
        content_indexes.create_index(client, family, tenant, body, revision=1, with_aliases=True)
    except Exception as exc:
        if "resource_already_exists_exception" in _error_text(exc):
            return EnsureResult(EnsureOutcome.EXISTS, capacity)
        raise
    return EnsureResult(EnsureOutcome.CREATED, capacity)


# ---------------------------------------------------------------------------
# Apply additions
# ---------------------------------------------------------------------------


def _has_field(mappings: Mapping[str, Any], field: str) -> bool:
    node: Mapping[str, Any] = mappings
    for part in field.split("."):
        child = (node.get("properties") or {}).get(part)
        if not isinstance(child, Mapping):
            return False
        node = child
    return True


def unmapped_paths(mappings: Mapping[str, Any], derivation: Derivation) -> tuple[str, ...]:
    """The ledger paths of ``derivation`` that ``mappings`` (from ``GET _mapping``) lacks."""
    return tuple(
        path for path, row in derivation.paths.items() if not _has_field(mappings, row.field)
    )


@dataclass(frozen=True)
class NamespaceOutcome:
    """One namespace of the apply step.

    Attributes:
        namespace: The namespace.
        added: The paths this run mapped; they go on to the backfill.
        pending: The paths a refusal leaves ``pending``.
        refused: Why the namespace was refused at ``total_fields.limit``, or ``None``.
            A refusal is recorded in the row's ``error`` and moves the row to
            ``refused-capacity``; the other namespaces proceed.
    """

    namespace: str
    added: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    refused: str | None = None


def apply_additions(
    client: Any,
    family: Family | str,
    tenant: str,
    derivations: Iterable[Derivation],
    *,
    hold_token: Callable[[], AbstractContextManager[Any]],
    revision: int | None = None,
) -> list[NamespaceOutcome]:
    """``GET _mapping``, then ``PUT _mapping`` every namespace that lacks paths.

    One namespace at a time, each ``PUT`` inside ``hold_token()`` (the owner's
    per-domain token bucket), each read back. Namespaces with nothing
    missing make no OpenSearch write and are not reported.

    Raises:
        TenantIndexError: a derivation of another family.
        MappingReadBackError: an accepted ``PUT`` that the read-back does not show.
    """
    family = Family(family)
    current = content_indexes.get_mapping(client, family, tenant, revision=revision)
    outcomes: list[NamespaceOutcome] = []
    for derivation in derivations:
        if derivation.family is not family:
            raise TenantIndexError(
                f"{derivation.namespace} is mapped in {derivation.family}, not {family}."
            )
        missing = unmapped_paths(current, derivation)
        if not missing:
            continue
        with hold_token():
            try:
                content_indexes.put_mapping(
                    client, family, tenant, derivation.mapping, revision=revision
                )
            except Exception as exc:
                if "Limit of total fields" not in _error_text(exc):
                    raise
                outcomes.append(
                    NamespaceOutcome(derivation.namespace, pending=missing, refused=str(exc))
                )
                continue
        current = content_indexes.get_mapping(client, family, tenant, revision=revision)
        still = unmapped_paths(current, derivation)
        if still:
            raise MappingReadBackError(
                f"{derivation.namespace}: the mapping read back lacks {', '.join(still)}."
            )
        outcomes.append(NamespaceOutcome(derivation.namespace, added=missing))
    return outcomes


# ---------------------------------------------------------------------------
# Steps 6 and 7: backfill
# ---------------------------------------------------------------------------

#: The ``update_by_query`` throttle.
BACKFILL_REQUESTS_PER_SECOND = 500

#: The backfill window: documents indexed since the path's ``introducedAt`` minus this
#:. Only writes between the publish and ``PUT _mapping`` lack the
#: mapping.
BACKFILL_WINDOW = timedelta(minutes=5)

#: The path's scope on each kind: the namespace is matched on this field. An
#: entity type id is its namespace.
BACKFILL_SCOPE_FIELD: Mapping[DocumentKind, str] = MappingProxyType(
    {
        DocumentKind.ASSET: "metadata_namespaces",
        DocumentKind.SEGMENT: "namespace",
        DocumentKind.ENTITY: "entity_type_id",
    }
)


def _backfill_body(scope: str, namespace: str, introduced_at: datetime | str) -> dict[str, Any]:
    """The query of a backfill: the namespace's documents indexed since the window opened."""
    if isinstance(introduced_at, str):
        introduced_at = from_iso(introduced_at)
    if introduced_at.tzinfo is None:
        raise TenantIndexError("introduced_at must carry a timezone.")
    since = to_iso((introduced_at - BACKFILL_WINDOW).astimezone(UTC))
    return {
        "query": {
            "bool": {
                "filter": [
                    {"term": {scope: namespace}},
                    {"range": {"indexed_at": {"gte": since}}},
                ]
            }
        }
    }


#: The field holding a document's own id, per kind that carries document events.
DOCUMENT_ID_FIELD: Mapping[DocumentKind, str] = MappingProxyType(
    {DocumentKind.ASSET: "asset_id", DocumentKind.ENTITY: "entity_id"}
)

#: Documents read per page when a finished backfill is announced.
BACKFILL_PAGE_SIZE = 500


@dataclass(frozen=True)
class BackfilledScope:
    """A namespace whose backfill finished: the documents it may have rewritten.

    ``introduced_at`` is the oldest ``introducedAt`` of the namespace's backfilled paths,
    the same value the backfill's window was measured from.
    """

    namespace: str
    kind: DocumentKind
    introduced_at: str


def backfilled_documents(
    client: Any, family: Family | str, tenant: str, scope: BackfilledScope
) -> Iterator[tuple[str, int]]:
    """``(document id, doc_seq)`` of every document a finished backfill covered.

    The backfill is an ``update_by_query`` and cannot say which documents it touched, so
    the same query is read back, paged with ``search_after``. The window holds only the
    documents written since the path was published, so the set is small. A kind with no
    document events yields nothing.
    """
    id_field = DOCUMENT_ID_FIELD.get(scope.kind)
    scope_field = BACKFILL_SCOPE_FIELD.get(scope.kind)
    if id_field is None or scope_field is None:
        return
    body = _backfill_body(scope_field, scope.namespace, scope.introduced_at)
    body.update(
        {"size": BACKFILL_PAGE_SIZE, "_source": [id_field, "doc_seq"], "sort": [{"doc_id": "asc"}]}
    )
    while True:
        response = content_indexes.search(
            client, family, scope.kind, tenant=tenant, body=body, lifecycle=False
        )
        hits = ((response or {}).get("hits") or {}).get("hits") or []
        for hit in hits:
            source = hit.get("_source") or {}
            if source.get(id_field):
                yield str(source[id_field]), int(source.get("doc_seq") or 0)
        if len(hits) < BACKFILL_PAGE_SIZE or not hits[-1].get("sort"):
            return
        body["search_after"] = hits[-1]["sort"]


def backfill(
    client: Any,
    family: Family | str,
    tenant: str,
    kind: DocumentKind | str,
    *,
    namespace: str,
    introduced_at: datetime | str,
) -> str:
    """Start the backfill of a namespace's added paths on one kind; returns the task id.

    An ``update_by_query`` through the kind's write alias (``assets_{t}_write``,
    ``segments_{t}_write`` or ``entities_{t}_write``) with ``wait_for_completion=false``,
    ``slices=auto``, the throttle and ``conflicts=proceed``. It filters on the kind (the
    system clause), the namespace scope and ``indexed_at >= introducedAt - 5 min``.

    Raises:
        TenantIndexError: a kind with no backfill scope (vectors have nothing to
            backfill), or a naive ``introduced_at``.
    """
    try:
        scope = BACKFILL_SCOPE_FIELD.get(DocumentKind(kind))
    except ValueError:
        scope = None
    if scope is None:
        raise TenantIndexError(f"{kind} documents have no backfill scope.")
    response = content_indexes.update_by_query(
        client,
        family,
        kind,
        tenant=tenant,
        body=_backfill_body(scope, namespace, introduced_at),
        wait_for_completion=False,
        slices="auto",
        requests_per_second=BACKFILL_REQUESTS_PER_SECOND,
        conflicts="proceed",
    )
    return str(response["task"])


# ---------------------------------------------------------------------------
# Rebuild to r{n+1}
# ---------------------------------------------------------------------------


def _next_revision(from_revision: int, to_revision: int) -> None:
    if to_revision != from_revision + 1:
        raise TenantIndexError(f"A rebuild goes from r{from_revision} to r{from_revision + 1}.")


def begin_rebuild(
    client: Any,
    family: Family | str,
    tenant: str,
    body: Mapping[str, Any],
    *,
    from_revision: int,
    to_revision: int,
) -> None:
    """Steps 1 and 2: create ``r{n+1}`` with the new body, then move the write alias to it.

    Resumable: an ``r{n+1}`` that already exists holds every write since its alias moved,
    so it is kept, never recreated. The caller records ``rebuildFrom: r{n}``.
    """
    _next_revision(from_revision, to_revision)
    try:
        content_indexes.create_index(
            client, family, tenant, body, revision=to_revision, with_aliases=False
        )
    except Exception as exc:
        if "resource_already_exists_exception" not in _error_text(exc):
            raise
    content_indexes.move_aliases(
        client, family, tenant, to_revision=to_revision, roles=[AliasRole.WRITE]
    )


def reindex_kinds(
    client: Any,
    family: Family | str,
    tenant: str,
    *,
    from_revision: int,
    to_revision: int,
    kinds: Iterable[DocumentKind | str] | None = None,
) -> list[str]:
    """One ``_reindex`` per kind (vectors: per field), each with its term; task ids.

    ``kinds`` defaults to the family's document kinds; vectors must name their fields.
    """
    _next_revision(from_revision, to_revision)
    family = Family(family)
    if kinds is None:
        if family is Family.VECTORS:
            raise TenantIndexError("A vectors rebuild names the vector fields to copy.")
        kinds = sorted(content_indexes.FAMILY_KINDS[family])
    tasks: list[str] = []
    for kind in kinds:
        response = content_indexes.reindex(
            client,
            family,
            kind,
            tenant=tenant,
            from_revision=from_revision,
            to_revision=to_revision,
            wait_for_completion=False,
        )
        tasks.append(str(response["task"]))
    return tasks


def finish_rebuild(
    client: Any, family: Family | str, tenant: str, *, from_revision: int, to_revision: int
) -> None:
    """Move every alias of the family to ``r{n+1}`` in one atomic ``_aliases`` call.

    For assets that is all four aliases together. The caller then clears
    ``rebuildFrom``, deletes ``r{n}`` after the rebuild delay and, for assets and
    entities, runs the tenant replay once (step 5).
    """
    _next_revision(from_revision, to_revision)
    content_indexes.move_aliases(
        client,
        family,
        tenant,
        to_revision=to_revision,
        roles=[AliasRole.READ, AliasRole.WRITE],
    )


def abandon_rebuild(
    client: Any, family: Family | str, tenant: str, *, from_revision: int, to_revision: int
) -> None:
    """Move the write alias back to ``r{n}`` and delete ``r{n+1}`` (assets and entities only).

    The caller clears ``rebuildFrom`` and replays the tenant, so the writes made in the
    window reach ``r{n}``.

    Raises:
        TenantIndexError: for vectors, which have no replay, so a vectors rebuild is only
            ever resumed.
    """
    _next_revision(from_revision, to_revision)
    if Family(family) is Family.VECTORS:
        raise TenantIndexError("A vectors rebuild is resumed, never abandoned.")
    content_indexes.move_aliases(
        client, family, tenant, to_revision=from_revision, roles=[AliasRole.WRITE]
    )
    content_indexes.delete_index(client, family, tenant, to_revision)


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


def erase_indexes(client: Any, family: Family | str, tenant: str) -> list[str]:
    """Delete the family's aliases, then every ``{family}_{t}_r*`` index; the names deleted.

    A not-found answer counts as done, so a repeated erasure succeeds. ``default`` is
    never erased.

    Raises:
        TenantIndexError: for the ``default`` tenant.
    """
    if tenant == "default":
        raise TenantIndexError("The default tenant is never erased.")
    try:
        content_indexes.delete_aliases(client, family, tenant)
    except Exception as exc:
        if not _is_not_found(exc):
            raise
    deleted: list[str] = []
    for index in content_indexes.list_indexes(client, family, tenant):
        if index.revision is None:
            continue
        try:
            content_indexes.delete_index(client, family, tenant, index.revision)
        except Exception as exc:
            if not _is_not_found(exc):
                raise
        deleted.append(index.name)
    return deleted


# ---------------------------------------------------------------------------
# Tenant replay
# ---------------------------------------------------------------------------


def replay[T](
    records: Iterable[T],
    send: Callable[[T], None],
    *,
    per_second: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Send every record to the owner's indexer, at most ``per_second``; the count sent.

    A replay re-sends one tenant's source records and is rate-limited. The
    owner pages its own rows and supplies ``send``; a failed send propagates, and
    because indexers write current state a replay can simply be repeated.

    Raises:
        TenantIndexError: a rate that is not positive.
    """
    if per_second <= 0:
        raise TenantIndexError("A replay rate is a positive number of records per second.")
    interval = 1.0 / per_second
    sent = 0
    started = clock()
    for record in records:
        due = started + sent * interval
        wait = due - clock()
        if wait > 0:
            sleep(wait)
        send(record)
        sent += 1
    return sent


# ---------------------------------------------------------------------------
# The CONTENTINDEX row
# ---------------------------------------------------------------------------


class RowConflictError(TenantIndexError):
    """A conditional row write lost: another writer moved the row, or it is tombstoned.

    The run fails and its FIFO message is retried. A retry re-reads the row, so a run
    that lost to a tombstone drops at step 1 and never rebuilds an erased tenant's index.
    """


def row_partition(family: Family | str) -> str:
    """``CONTENTINDEX#{family}``: the partition key of every row of one family.

    The sort key is the bare tenant id, so one Query lists a family's tenants for a sweep
    or a SYSTEM fan-out, and the key lies outside the tenant's own partition, so tenant
    erasure never removes the tombstone.
    """
    return f"CONTENTINDEX#{Family(family).value}"


#: A namespace's backfill is reported ``failed`` once it has failed this many reconcile runs in
#: a row. One failure is routine (a lost task, a throttled shard) and the next sweep repairs it,
#: so a single failure only counts; the second consecutive one is a backfill that is not mending.
BACKFILL_FAILED_AFTER = 2

#: The failure text kept on the row is the start of the engine's answer, not all of it.
BACKFILL_ERROR_LIMIT = 300


@dataclass(frozen=True)
class BackfillFailure:
    """A namespace's backfill failing in a row, as the last poll saw it.

    Attributes:
        count: Reconcile runs in a row that found the backfill failed or lost.
        error: Why the last of them failed.
        at: When the last of them failed.
    """

    count: int
    error: str
    at: str

    @property
    def failing(self) -> bool:
        """Whether the backfill has failed enough runs in a row to be called failed."""
        return self.count >= BACKFILL_FAILED_AFTER


@dataclass(frozen=True)
class ContentIndexRow:
    """One ``CONTENTINDEX#{family}#{tenant}`` row.

    Attributes:
        tenant: The tenant; the row's sort key.
        state: The :class:`IndexState`.
        physical_index: The current physical revision's index name.
        rebuild_from: The previous revision while a rebuild runs, else ``None``.
        ledger_revisions: ``{namespace: revision}`` read in the last run.
        ext_versions: ``{namespace: extVersion}`` read in the last run. Step 8 loops when
            either number moved, so the row keeps both halves of the pair it compares.
        paths: ``{path: PathState}``.
        tasks: ``{namespace: task id}`` for the backfills still open, which is what step 7
            polls, resubmits or finishes on the next run.
        baseline_revision: The owner's ``BASELINE_REVISION`` last applied to this index,
            so the deploy custom resource's baseline additions are idempotent.
        last_run_at: When the last run finished.
        pending_since: When this row FIRST entered ``pending-schemas`` and has stayed
            there, else ``None``. The age alarm needs how long the catalog
            has been unreadable for this tenant, which ``last_run_at`` cannot say: it
            moves on every retry, so an outage of any length looks seconds old.
        error: The last failure, namespace and reason.
        backfill_failures: ``{namespace: BackfillFailure}`` for the backfills whose last poll
            found them failed or lost. An entry is removed when a later backfill of the
            namespace finishes clean, so a transient failure leaves no trace once repaired.
        revision: The write counter: the condition of every row write, and the
            ``revision`` carried by ``ContentIndexReconciled``.
    """

    tenant: str
    state: IndexState = IndexState.PROVISIONING
    physical_index: str | None = None
    rebuild_from: str | None = None
    ledger_revisions: Mapping[str, int] = MappingProxyType({})
    ext_versions: Mapping[str, int] = MappingProxyType({})
    paths: Mapping[str, PathState] = MappingProxyType({})
    tasks: Mapping[str, str] = MappingProxyType({})
    baseline_revision: int = 0
    last_run_at: str | None = None
    pending_since: str | None = None
    error: str | None = None
    backfill_failures: Mapping[str, BackfillFailure] = MappingProxyType({})
    revision: int = 0

    @property
    def tombstoned(self) -> bool:
        """Whether reconcile must stop and parked writes must be dropped."""
        return self.state is IndexState.TOMBSTONED

    def paths_in(self, state: PathState) -> tuple[str, ...]:
        """The paths in one state, sorted, so two equal rows give one event detail."""
        return tuple(sorted(path for path, value in self.paths.items() if value is state))

    def stamps(self) -> dict[str, tuple[int, int]]:
        """``{namespace: (revision, extVersion)}``: what step 8 compares."""
        return {
            namespace: (revision, int(self.ext_versions.get(namespace, 0)))
            for namespace, revision in self.ledger_revisions.items()
        }


class RowStore(Protocol):
    """The owner's table adapter for its own family's rows.

    Each owner keeps its rows in its own table — assets in the assets table, entities in
    the entities table, vectors in the Config table — so this is a protocol, not a class:
    the shared loop never names a table or a boto3 client.
    """

    def get(self, tenant: str) -> ContentIndexRow | None:
        """The row, or ``None`` when the tenant has none yet."""

    def put(self, row: ContentIndexRow) -> ContentIndexRow:
        """Write ``row``, conditional on its ``revision`` and on ``state <> tombstoned``.

        Returns the row as written, with ``revision`` incremented.

        Raises:
            RowConflictError: the condition failed.
        """

    def tenants(self) -> Iterable[str]:
        """Every tenant of this family that is not tombstoned, for sweeps and fan-out."""

    def delete(self, tenant: str) -> None:
        """Delete the tenant's row once its erasure is done. Absent is success."""


# ---------------------------------------------------------------------------
# Triggers and the reconcile run
# ---------------------------------------------------------------------------

#: The detail-types that create a row. ``TenantProvisioningRetried`` is
#: accepted before U9 ships its emitter, so a retry converges the day it does; a rule only
#: names a detail type in the unit that emits it, which is why this set is wider than any
#: rule.
CREATE_TRIGGERS: frozenset[str] = frozenset(
    {"TenantCreated", "TenantReactivated", "TenantProvisioningRetried"}
)

#: The detail-type that tombstones a row. For a family with an owner (below) the indexes
#: stay until the owner acknowledges; a family without one erases them at once.
TOMBSTONE_TRIGGERS: frozenset[str] = frozenset({"TenantDeletionRequested"})

#: The detail-type of the owning domain's erasure acknowledgement: the signal that no
#: writer of the family's documents is left, so its indexes can go.
ERASURE_ACK_TRIGGER = "TenantDataErased"

#: The domain whose ``TenantDataErased`` ack releases a family's index deletion, as
#: ``(EventBridge source, ack domain)``. Deleting an index while the owner's erasure is
#: still running is the race: a write in flight meets a missing index before the owner has
#: recorded that the tenant is being erased. After the ack the owner has recorded it (and
#: finished), so a late write finds the signal. Vectors have no document indexer, so no
#: owner and no wait.
ERASURE_OWNERS: Mapping[Family, tuple[str, str]] = MappingProxyType(
    {
        Family.ASSETS: ("media-lake.assets", "assets"),
        Family.ENTITIES: ("media-lake.entities", "entities"),
    }
)

#: The router's own message for a periodic sweep, which carries no event.
SWEEP_MODE = "sweep"

#: How many times one run re-reads the sources after step 8 found moved revisions. A
#: publish that lands after the cap waits behind this run in its FIFO group, so
#: the cap bounds one invocation instead of dropping work.
RECONCILE_LOOP_LIMIT = 5


@dataclass(frozen=True)
class ReconcileMessage:
    """One message on an owner's reconcile FIFO queue.

    The router turns every trigger — a tenant or schema event, a sweep tick, a deploy
    fan-out — into one of these per (family, tenant), because EventBridge FIFO targets
    accept only a static group id.

    Attributes:
        family: The family to reconcile.
        tenant: The tenant to reconcile. Never ``SYSTEM``: a SYSTEM publish fans out to
            one message per tenant.
        detail_type: The triggering detail-type, or ``""`` for a sweep or deploy message.
            It decides only whether the message may create a row or
            tombstones it.
        event_id: The triggering event's id, which the FIFO deduplication id is built
            from. Deduplication is per event id and never per time bucket: a per-minute id
            would drop a publish that lands after the run has read the ledgers.
        trigger: Why the run happens: ``publish``, ``platform-publish``, ``lifecycle``,
            ``sweep`` or ``deploy``. Logged, and repeated on ``ContentIndexReconciled``.
    """

    family: str
    tenant: str
    detail_type: str = ""
    event_id: str = ""
    trigger: str = "lifecycle"

    @property
    def creates_row(self) -> bool:
        """Whether this message may create the row."""
        return self.detail_type in CREATE_TRIGGERS

    @property
    def tombstones(self) -> bool:
        """Whether this message belongs to a tenant erasure (the request or the owner's ack)."""
        return self.detail_type in TOMBSTONE_TRIGGERS or self.detail_type == ERASURE_ACK_TRIGGER

    @property
    def group_id(self) -> str:
        """``{family}#{tenant}``: what makes runs for one pair strictly serial."""
        return f"{self.family}#{self.tenant}"

    @property
    def dedupe_id(self) -> str:
        """``{eventId}#{tenant}``. A sweep or deploy message, which carries no
        event id, falls back to its trigger and the group, so repeated ticks of one sweep
        collapse while a tenant's event never collapses into another's."""
        return f"{self.event_id or self.trigger}#{self.tenant}"

    def body(self) -> dict[str, Any]:
        """The message body the router sends and the reconciler reads."""
        return {
            "family": self.family,
            "tenant_id": self.tenant,
            "detail_type": self.detail_type,
            "event_id": self.event_id,
            "trigger": self.trigger,
        }

    @classmethod
    def from_body(cls, raw: Mapping[str, Any]) -> ReconcileMessage:
        """Read a message body.

        Raises:
            TenantIndexError: no tenant, so there is nothing to reconcile and guessing
                one would reconcile the wrong tenant's index.
        """
        tenant = str(raw.get("tenant_id") or raw.get("tenant") or "")
        if not tenant:
            raise TenantIndexError("A reconcile message carries no tenant.")
        return cls(
            family=str(raw.get("family") or ""),
            tenant=tenant,
            detail_type=str(raw.get("detail_type") or ""),
            event_id=str(raw.get("event_id") or ""),
            trigger=str(raw.get("trigger") or "lifecycle"),
        )


#: The EventBridge entry limit ``ContentIndexReconciled`` is checked against before it is
#: published. EventBridge raised it from 256 KB in January 2026; five Regions
#: keep 256 KB, where a large tenant's event can exceed the cap, so the number is named
#: here rather than inherited from the repo's older 256 KB size tests.
MAX_EVENT_DETAIL_BYTES = 1024 * 1024


@dataclass(frozen=True)
class CatalogRead:
    """One read of the owner's mapping sources.

    The adapter — not this module — knows what a failure looks like, so a non-2xx from
    ``/v1/schemas/blocks`` arrives as ``error`` rather than as an exception, and an empty catalog
    is never inferred from an outage.

    Attributes:
        items: The catalog items. Each must carry ``namespace``, ``kind``, ``revision``
            and ``ext_version``, and answer ``derivation()`` (a
            :class:`~shared_utilities.content_mapping.Derivation`), ``introduced_at()``
            and ``flagged_paths()`` (the indexes service's block catalog adapter).
        error: Why the read failed, or ``None``. Non-``None`` means ``pending-schemas``.
    """

    items: tuple[Any, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class ReconcileResult:
    """What one run did, and what its owner publishes.

    Attributes:
        row: The row as written, or as read when the run dropped the message.
        dropped: The row is tombstoned, or absent and the trigger does not create one.
        created: This run created the index.
        pending_schemas: The source read failed; the message is returned for retry.
        refused_capacity: The capacity guard refused creation, or a namespace was refused
            at ``total_fields.limit``. The caller raises the capacity alarm.
        refused_creation: The refusal was the capacity guard's, at creation, so the run
            stopped at step 2 and there is no index and no event.
        capacity: What the guard read, when it ran.
        added_paths: Paths that are mapped and still backfilling.
        ready_paths: Paths that became ready during this run.
        flagged_paths: ``{path key: {kind, type, flags}}`` from the bodies read in step 3.
        namespaces: The apply step's outcome per namespace.
        loops: How many times the run re-read the sources (1 when revisions never moved).
        mapped_fields: How many fields the index's mapping now holds, counted with the
            counter a publish charges against the field budget. 0 on a run that
            stopped before step 9. The caller emits it for the capacity alarm;
            nothing else computes it.
        backfilled: The namespaces whose backfill finished in this run. Each may have
            rewritten documents, so the caller announces them (``backfilled_documents``).
    """

    row: ContentIndexRow | None
    dropped: bool = False
    created: bool = False
    pending_schemas: bool = False
    refused_capacity: bool = False
    refused_creation: bool = False
    capacity: Capacity | None = None
    added_paths: tuple[str, ...] = ()
    ready_paths: tuple[str, ...] = ()
    flagged_paths: Mapping[str, Any] = MappingProxyType({})
    namespaces: tuple[NamespaceOutcome, ...] = ()
    mapped_fields: int = 0
    loops: int = 0
    backfilled: tuple[BackfilledScope, ...] = ()

    @property
    def reconciled(self) -> bool:
        """Whether the run reached step 9, so its owner emits ``ContentIndexReconciled``.

        A capacity refusal at CREATION stops the run, so there is no index
        and no event: a ``ContentIndexReconciled`` would tell search to bind fields on an
        index that does not exist. A namespace refused at ``total_fields.limit`` (step 5)
        is different — the other namespaces proceeded, so the run reaches step 9 and
        emits, with the refused paths left ``pending``.
        """
        return (
            self.row is not None
            and not self.dropped
            and not self.pending_schemas
            and not self.refused_creation
        )


def _pending_schemas(
    row: ContentIndexRow,
    physical_index: str | None,
    error: str,
    paths: Mapping[str, PathState],
    tasks: Mapping[str, str],
    baseline_revision: int,
    now: Callable[[], datetime],
    failures: Mapping[str, BackfillFailure] | None = None,
) -> ContentIndexRow:
    """The ``pending-schemas`` row, keeping the bookkeeping this pass accumulated.

    Both exits (step 3 and step 8's re-check) come through here. They MUST carry ``paths``
    and ``tasks``: the ``PUT _mapping`` and the ``update_by_query`` this pass already
    issued are server-side and survive, so a row written without them loses the only
    record of them. On the redelivered message ``apply_additions`` then finds nothing
    missing and skips the namespace, so the path is never re-recorded and its backfill
    task is never polled or resubmitted — a backfill that failed is never retried, while
    the path counts as ready (a mapped path absent from ``paths`` is ready) for ever.

    ``pending_since`` is stamped on the way in and kept across repeats, so the age alarm
    measures how long this tenant has been unable to read the catalog rather than how
    long ago the last attempt was.
    """
    return replace(
        row,
        state=IndexState.PENDING_SCHEMAS,
        physical_index=physical_index,
        paths=MappingProxyType(dict(paths)),
        tasks=MappingProxyType(dict(tasks)),
        backfill_failures=MappingProxyType(
            dict(row.backfill_failures if failures is None else failures)
        ),
        error=f"schemas: {error}",
        last_run_at=to_iso(now()),
        pending_since=(
            row.pending_since
            if row.state is IndexState.PENDING_SCHEMAS and row.pending_since
            else to_iso(now())
        ),
        baseline_revision=baseline_revision or row.baseline_revision,
    )


def _derivations(items: Iterable[Any], kinds: Mapping[str, DocumentKind]) -> list[Derivation]:
    """Every visible namespace of our kinds, as the catalog adapter derived it.

    Schema generates each published major's mapping at publish, so the adapter hands the
    loop a ready :class:`Derivation` (``item.derivation()``) rather than a ledger to
    derive from. Sorted by namespace, so two runs over one catalog issue the same calls in
    the same order and a test can read them.
    """
    derived: list[Derivation] = []
    for item in sorted(items, key=lambda item: str(item.namespace)):
        kind = str(item.kind)
        if kind not in kinds:
            continue
        derivation = item.derivation()
        if derivation.mapping:
            derived.append(derivation)
    return derived


def _earliest(introduced: Mapping[str, str], paths: Iterable[str]) -> str | None:
    """The oldest ``introducedAt`` among ``paths``: the backfill window's start."""
    stamps = sorted(introduced[path] for path in paths if path in introduced)
    return stamps[0] if stamps else None


def _backfill_error(status: Mapping[str, Any]) -> str:
    """Why a backfill failed, from its task status; a lost task has no status to read."""
    if not status:
        return "the backfill task was not found"
    response = status.get("response") or {}
    failures = response.get("failures") or []
    detail = status.get("error") or (failures[0] if failures else None)
    text = f"the backfill finished with failures: {detail}" if detail else "the backfill failed"
    return text[:BACKFILL_ERROR_LIMIT]


def _task_finished(status: Mapping[str, Any]) -> bool | None:
    """``True`` finished clean, ``False`` finished with failures, ``None`` still running."""
    if not status.get("completed", False):
        return None
    response = status.get("response") or {}
    return not (response.get("failures") or status.get("error"))


def reconcile(
    client: Any,
    family: Family | str,
    tenant: str,
    *,
    index_body: Mapping[str, Any],
    kinds: Mapping[str, DocumentKind],
    store: RowStore,
    read_catalog: Callable[[bool], CatalogRead],
    hold_token: Callable[[], AbstractContextManager[Any]],
    creates_row: bool,
    baseline_revision: int = 0,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    loop_limit: int = RECONCILE_LOOP_LIMIT,
) -> ReconcileResult:
    """Make one tenant's index of one family match its sources: the nine steps of 21.4.

    Args:
        client: The OpenSearch client. Every call that names the family goes through
            ``content_indexes``.
        family: The family this reconciler owns.
        tenant: The tenant.
        index_body: The owner's ``index_mapping.index_body()``: settings and baseline, no
            aliases — ``content_indexes`` adds those.
        kinds: ``{schema kind: document kind}`` for the kinds this family maps. A catalog
            item of any other kind is skipped, so one owner never maps another's ledgers.
        store: The owner's row adapter.
        read_catalog: ``read_catalog(full)`` returns a :class:`CatalogRead`. ``full`` asks
            for the ledgers and bodies of step 3; ``False`` is step 8's revisions-only
            re-check.
        hold_token: The per-domain ``PUT _mapping`` token bucket.
        creates_row: Whether this message may create the row: true for
            ``TenantCreated``, ``TenantReactivated`` and ``TenantProvisioningRetried``.
        baseline_revision: The owner's ``BASELINE_REVISION``, recorded on the row.
        now: Injectable clock.
        loop_limit: The step 8 loop cap.

    Returns:
        What the run did. The caller publishes ``ContentIndexReconciled`` when
        :attr:`ReconcileResult.reconciled`, and raises on ``pending_schemas`` so the FIFO
        message is retried.

    Raises:
        TenantIndexError: a step could not complete; the message is retried.
        RowConflictError: a conditional row write lost, including to a tombstone.
    """
    family = Family(family)
    row = store.get(tenant)

    # Step 1. The tombstone is checked FIRST, so nothing recreates an erased tenant's
    # index and no late TenantCreated can rebuild it.
    if row is not None and row.tombstoned:
        return ReconcileResult(row=row, dropped=True)
    if row is None:
        if not creates_row:
            # Any other trigger is dropped: the tenant's create run reads every ledger
            # anyway, so nothing is lost by not inventing a row here.
            return ReconcileResult(row=None, dropped=True)
        row = store.put(ContentIndexRow(tenant=tenant, state=IndexState.PROVISIONING))

    # Step 2. Create the index if its write alias is missing. The capacity guard runs
    # ONLY here.
    ensure = ensure_index(client, family, tenant, index_body)
    if ensure.outcome is EnsureOutcome.REFUSED_CAPACITY:
        row = store.put(
            replace(
                row,
                state=IndexState.REFUSED_CAPACITY,
                error=(
                    f"capacity: the cluster is at its shard margin for {family.value}"
                    + (f" ({ensure.capacity.describe()})" if ensure.capacity else "")
                ),
                last_run_at=to_iso(now()),
            )
        )
        return ReconcileResult(
            row=row, refused_capacity=True, refused_creation=True, capacity=ensure.capacity
        )
    created = ensure.outcome is EnsureOutcome.CREATED
    physical_index = row.physical_index or content_indexes.physical(family, tenant, 1)

    paths = dict(row.paths)
    tasks = dict(row.tasks)
    stuck = dict(row.backfill_failures)
    # Namespaces whose failure this run already counted: a run loops when a publish lands
    # mid-run, and one run is one attempt however many times it polls.
    failed_this_run: set[str] = set()
    # What step 3 read in the CURRENT pass. Step 8 compares against this and not against
    # the row: the question it asks is "did a publish land while this run was working",
    # and comparing against the row would instead re-run the whole pass once for every
    # change the run has just applied.
    stamps: dict[str, tuple[int, int]] = {}
    ready_now: set[str] = set()
    # Namespaces whose backfill this pass submitted, so step 7 does not poll a task it
    # has only just created.
    started_now: set[str] = set()
    flagged: dict[str, Any] = {}
    outcomes: list[NamespaceOutcome] = []
    refused: list[str] = []
    backfilled: list[BackfilledScope] = []
    loops = 0

    for _ in range(max(1, loop_limit)):
        loops += 1
        # Step 3. Read the sources. A non-2xx is never an empty catalog.
        read = read_catalog(True)
        if read.error is not None:
            row = store.put(
                _pending_schemas(
                    row, physical_index, read.error, paths, tasks, baseline_revision, now, stuck
                )
            )
            return ReconcileResult(row=row, created=created, pending_schemas=True, loops=loops)

        # Step 4. Derive from type alone, every path ever published.
        derivations = _derivations(read.items, kinds)
        introduced = {
            item.namespace: item.introduced_at() for item in read.items if str(item.kind) in kinds
        }
        flagged = {}
        stamps = {}
        for item in read.items:
            if str(item.kind) in kinds:
                flagged.update(item.flagged_paths())
                stamps[item.namespace] = (int(item.revision), int(item.ext_version))

        # Step 5. Apply additions, one namespace at a time, each read back. With nothing
        # derived there is nothing to compare a ``GET _mapping`` against, so a tenant that
        # can see no namespace of this family costs no OpenSearch call at all.
        outcomes = (
            list(
                apply_additions(
                    client, family, tenant, derivations, hold_token=hold_token, revision=None
                )
            )
            if derivations
            else []
        )
        by_namespace = {derivation.namespace: derivation for derivation in derivations}
        refused = [
            f"{outcome.namespace}: {outcome.refused}" for outcome in outcomes if outcome.refused
        ]
        by_outcome = {outcome.namespace: outcome for outcome in outcomes}
        for outcome in outcomes:
            for path in outcome.pending:
                paths[mapping_path(outcome.namespace, path)] = PathState.PENDING
        for derivation in derivations:
            outcome = by_outcome.get(derivation.namespace) or NamespaceOutcome(derivation.namespace)
            if outcome.refused:
                continue
            keyed = by_namespace[outcome.namespace]
            prefix = f"{METADATA}.{outcome.namespace}."
            # A path an earlier run left pending without a refusal is mapped by now (only a
            # refusal leaves one unmapped), and it was never backfilled. It joins this run's
            # added paths, so a pending path is always revisited and never stays for ever.
            waiting = tuple(
                key.removeprefix(prefix)
                for key, state in sorted(paths.items())
                if state is PathState.PENDING
                and key.startswith(prefix)
                and key.removeprefix(prefix) in derivation.paths
                and key.removeprefix(prefix) not in outcome.added
            )
            to_backfill = (*outcome.added, *waiting)
            if not to_backfill:
                continue
            # Step 6. Backfill the namespace's added paths on each kind it maps, over the
            # documents written since the path appeared.
            keys = [mapping_path(outcome.namespace, path) for path in to_backfill]
            # A namespace holds ONE task id, and step 7 marks EVERY backfilling
            # path of the namespace ready when that task finishes. So a task that
            # replaces one still recorded must cover the paths the earlier one was
            # working on: scoping it to this pass's ``added`` alone would drop the
            # earlier, older window and then report its paths ready anyway, leaving
            # those documents unindexed for that path with no alarm. Widen to the
            # oldest ``introducedAt`` of every still-backfilling path of the namespace,
            # exactly as step 7's resubmit does below.
            widen = [
                key.removeprefix(f"{METADATA}.{outcome.namespace}.")
                for key, state in paths.items()
                if state is PathState.BACKFILLING
                and key.startswith(f"{METADATA}.{outcome.namespace}.")
            ]
            stamps_of = introduced.get(outcome.namespace) or {}
            # A path with no time of its own cannot predate its namespace, so the oldest
            # time of any path of the namespace bounds the window.
            since = _earliest(stamps_of, [*to_backfill, *widen]) or _earliest(
                stamps_of, list(stamps_of)
            )
            document_kind = kinds[str(keyed.kind)]
            if since is None:
                # No ``introducedAt`` means no window to scope a backfill to, so the
                # paths are mapped and left pending rather than swept over every document.
                for key in keys:
                    paths[key] = PathState.PENDING
                continue
            tasks[outcome.namespace] = backfill(
                client,
                family,
                tenant,
                document_kind,
                namespace=outcome.namespace,
                introduced_at=since,
            )
            started_now.add(outcome.namespace)
            for key in keys:
                paths[key] = PathState.BACKFILLING

        # Step 7. Poll the open backfills, resubmit what failed or was lost, and mark
        # finished paths ready.
        for namespace, task_id in list(tasks.items()):
            if namespace in started_now:
                # Submitted moments ago in step 6; polling it here would only ask whether
                # an ``update_by_query`` with ``wait_for_completion=false`` has finished
                # in the time it took to return its task id.
                continue
            status: Mapping[str, Any] = {}
            try:
                status = content_indexes.task_status(client, task_id)
                finished = _task_finished(status)
            except Exception as exc:
                if not _is_not_found(exc):
                    raise
                finished = False  # a lost task is resubmitted, never assumed done
                # LOUD, because a silent one cost this release four hours of diagnosis.
                # On a test deployment every poll of a COMPLETED task answered 404: the result of an
                # ``update_by_query`` with ``wait_for_completion=false`` is stored in the
                # ``.tasks`` index, and FGAC answered ``index_not_found`` rather than 403
                # for an index the reconcile role had no permission on (it leaks less).
                # This branch read that as "lost", resubmitted, and did it again every
                # sweep: 20 tasks re-issued every 15 minutes for hours, no path ever
                # reaching ``ready``, the run reporting success, and nothing in any log or
                # on any DLQ. The grant is fixed (``.tasks`` is now a read-only pattern of
                # both reconcile categories) but the branch stays noisy, because "the task
                # is gone" is never normal and must never again be inferable only by
                # watching task ids change in DynamoDB.
                # The cause goes in the MESSAGE, not only in ``extra``: Powertools keeps
                # ``extra`` in the structured record, so a plain formatter shows none of
                # it, and this line's whole value is telling whoever reads it where to
                # look first.
                logger.warning(
                    "Backfill task is gone; resubmitting the same window. A 404 here "
                    "usually means no read permission on '.tasks' (FGAC answers "
                    "index_not_found, not 403) rather than a task that never existed.",
                    extra={
                        "tenant_id": tenant,
                        "family": family.value,
                        "namespace": namespace,
                        "task_id": task_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            if finished is None:
                continue
            if finished is False and namespace not in failed_this_run:
                failed_this_run.add(namespace)
                previous = stuck.get(namespace)
                stuck[namespace] = BackfillFailure(
                    count=(previous.count if previous else 0) + 1,
                    error=_backfill_error(status),
                    at=to_iso(now()),
                )
            keys = [
                key
                for key, state in paths.items()
                if state is PathState.BACKFILLING and key.startswith(f"{METADATA}.{namespace}.")
            ]
            if finished:
                del tasks[namespace]
                stuck.pop(namespace, None)
                done_kind = next(
                    (str(item.kind) for item in read.items if item.namespace == namespace), None
                )
                done_since = _earliest(
                    introduced.get(namespace) or {},
                    [key.removeprefix(f"{METADATA}.{namespace}.") for key in keys],
                )
                if done_kind in kinds and done_since is not None:
                    backfilled.append(BackfilledScope(namespace, kinds[done_kind], done_since))
                for key in keys:
                    paths[key] = PathState.READY
                    ready_now.add(key)
                continue
            # WHY we are resubmitting, in the log, because the resubmit itself was silent
            # and that silence cost a second diagnosis cycle. A backfill that finishes with
            # failures is retried for ever otherwise: the ``.tasks`` grant stopped the 404s
            # (so the branch above is quiet), yet the task ids kept rotating every sweep,
            # and nothing anywhere recorded what the failures WERE. ``_task_finished``
            # collapses "completed with failures" and "task carried an error" into one
            # ``False``, so both are spelled out here.
            if status:
                response = status.get("response") or {}
                failures = response.get("failures") or []
                logger.warning(
                    "Backfill finished with failures; resubmitting the same window. A "
                    "backfill that fails the same way every sweep will never reach "
                    "'ready' and needs the failure below fixed, not another retry.",
                    extra={
                        "tenant_id": tenant,
                        "family": family.value,
                        "namespace": namespace,
                        "task_id": task_id,
                        "failure_count": len(failures),
                        # Bounded: a by-query failure list can be one entry per document.
                        "failures": failures[:3],
                        "task_error": status.get("error"),
                        "took_ms": response.get("took"),
                        "total": response.get("total"),
                        "updated": response.get("updated"),
                        "version_conflicts": response.get("version_conflicts"),
                    },
                )
            # A resubmission re-runs the SAME window as the original, measured from the
            # oldest still-backfilling path of the namespace. Restarting it from "now"
            # instead would narrow the window to nothing and leave exactly the documents
            # the backfill exists for unindexed.
            prefix = f"{METADATA}.{namespace}."
            since = _earliest(
                introduced.get(namespace) or {},
                [key.removeprefix(prefix) for key in keys],
            )
            item_kind = next(
                (str(item.kind) for item in read.items if item.namespace == namespace), None
            )
            if item_kind is None or item_kind not in kinds or not keys:
                del tasks[namespace]
                stuck.pop(namespace, None)
                continue
            tasks[namespace] = backfill(
                client,
                family,
                tenant,
                kinds[item_kind],
                namespace=namespace,
                introduced_at=since or to_iso(now()),
            )

        # Step 8. Re-check and loop when a publish landed mid-run.
        recheck = read_catalog(False)
        if recheck.error is not None:
            row = store.put(
                _pending_schemas(
                    row, physical_index, recheck.error, paths, tasks, baseline_revision, now, stuck
                )
            )
            return ReconcileResult(row=row, created=created, pending_schemas=True, loops=loops)
        fresh = {
            item.namespace: (int(item.revision), int(item.ext_version))
            for item in recheck.items
            if str(item.kind) in kinds
        }
        if fresh == stamps:
            break
        stamps = fresh

    # How full this index's mapping now is, counted with the SAME counter a publish
    # charges against the field budget, so the capacity alarm and
    # the budget speak in one unit. Nothing else in the system computes this number.
    #
    # Only when the run derived something, which keeps step 5's property that a tenant
    # able to see no namespace of this family costs NO OpenSearch call at all. Such a
    # tenant's index holds the baseline and nothing else, three orders of magnitude from
    # the limit, so there is nothing for the alarm to watch — and reporting 0 for it
    # would drag a Maximum-across-tenants statistic the wrong way. The caller emits only
    # what was measured.
    mapped_fields = 0
    if derivations:
        mapped_fields = count_mapped_fields(
            (content_indexes.get_mapping(client, family, tenant, revision=None) or {}).get(
                "properties"
            )
            or {}
        )

    # Step 9. Write the row, conditionally, then the caller emits.
    row = store.put(
        replace(
            row,
            state=IndexState.REFUSED_CAPACITY if refused else IndexState.ACTIVE,
            physical_index=physical_index,
            ledger_revisions=MappingProxyType(
                {namespace: pair[0] for namespace, pair in sorted(stamps.items())}
            ),
            ext_versions=MappingProxyType(
                {namespace: pair[1] for namespace, pair in sorted(stamps.items()) if pair[1]}
            ),
            paths=MappingProxyType(dict(sorted(paths.items()))),
            tasks=MappingProxyType(dict(sorted(tasks.items()))),
            backfill_failures=MappingProxyType(dict(sorted(stuck.items()))),
            baseline_revision=baseline_revision or row.baseline_revision,
            last_run_at=to_iso(now()),
            # The run read the catalog, so whatever outage held this tenant in
            # ``pending-schemas`` is over and its age must stop being reported.
            pending_since=None,
            error="; ".join(refused) if refused else None,
        )
    )
    return ReconcileResult(
        row=row,
        created=created,
        refused_capacity=bool(refused),
        capacity=ensure.capacity,
        added_paths=row.paths_in(PathState.BACKFILLING),
        ready_paths=tuple(sorted(ready_now)),
        flagged_paths=MappingProxyType(dict(sorted(flagged.items()))),
        namespaces=tuple(outcomes),
        loops=loops,
        mapped_fields=mapped_fields,
        backfilled=tuple(backfilled),
    )


# ---------------------------------------------------------------------------
# Tombstone and erasure
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EraseResult:
    """The outcome of one ``TenantDeletionRequested`` message."""

    row: ContentIndexRow
    deleted: tuple[str, ...] = ()


def tombstone_tenant(
    family: Family | str,
    tenant: str,
    *,
    store: RowStore,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ContentIndexRow:
    """Tombstone the tenant's row so no run reconciles or creates its indexes again.

    The row is written first and unconditionally, so a run queued behind this message in
    the same FIFO group drops at step 1. The indexes stay: see ``ERASURE_OWNERS``.
    """
    if str(tenant) == "default":
        raise TenantIndexError("The default tenant is never erased.")
    existing = store.get(tenant)
    return store.put(
        replace(
            existing or ContentIndexRow(tenant=tenant),
            state=IndexState.TOMBSTONED,
            last_run_at=to_iso(now()),
            error=None,
            tasks=MappingProxyType({}),
        )
    )


def erase_tenant(
    client: Any,
    family: Family | str,
    tenant: str,
    *,
    store: RowStore,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> EraseResult:
    """Tombstone the row, then delete the family's aliases and indexes.

    The row is written first and unconditionally, so a run queued behind this message in
    the same FIFO group drops at step 1 even if the index deletion then fails and the
    message is retried. The caller acknowledges with ``TenantDataErased {domain}``.

    Raises:
        TenantIndexError: for the ``default`` tenant, which is never erased.
    """
    family = Family(family)
    row = tombstone_tenant(family, tenant, store=store, now=now)
    return EraseResult(row=row, deleted=tuple(erase_indexes(client, family, tenant)))


# ---------------------------------------------------------------------------
# Writes while an index is missing
# ---------------------------------------------------------------------------


class ParkOutcome(StrEnum):
    """What an indexer does with a write that could not reach its index."""

    #: Not an ``index_not_found``: the failure is the caller's to handle.
    RAISE = "raise"
    #: The index is missing and the tenant is live: park the message and retry it.
    PARK = "park"
    #: The tenant is tombstoned: a parked write for an erased tenant is dropped.
    DROP = "drop"
    #: Parked longer than the parking window: send it to the DLQ.
    DEAD_LETTER = "dead-letter"


#: How long a write is retried from the parked queue before it is dead-lettered. The
#: parked-queue age alarm fires well inside this window.
PARK_WINDOW = timedelta(hours=24)


def is_index_not_found(exc: BaseException) -> bool:
    """Whether a write failed because the INDEX is missing.

    Stricter than :func:`_is_not_found`, deliberately: that one also accepts a bare 404,
    which a by-id read of a document that does not exist also answers. Parking such a
    failure would hold a message for a day and then dead-letter it, with the real cause
    one level down. ``action.auto_create_index`` names the exception
    (``index_not_found_exception``, verified for every family and per item in a
    bulk), so the name is available and is what this matches on.
    """
    return "index_not_found" in _error_text(exc)


def park_outcome(
    error: BaseException,
    *,
    row: ContentIndexRow | None,
    first_parked_at: datetime | str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    window: timedelta = PARK_WINDOW,
) -> ParkOutcome:
    """Decide what to do with a failed index write.

    ``action.auto_create_index`` refuses a write to a missing family index with a 404
    ``index_not_found_exception``, so a missing index is recognisable and is
    retryable; anything else is not this function's business and is raised.

    Args:
        error: The failure the write raised.
        row: The tenant's ``CONTENTINDEX`` row, or ``None`` when it has none yet.
        first_parked_at: When this message was first parked, if it has been before.
        now: Injectable clock.
        window: The retry window.
    """
    if not is_index_not_found(error):
        return ParkOutcome.RAISE
    if row is not None and row.tombstoned:
        return ParkOutcome.DROP
    if first_parked_at is None:
        return ParkOutcome.PARK
    parked = from_iso(first_parked_at) if isinstance(first_parked_at, str) else first_parked_at
    if parked.tzinfo is None:
        raise TenantIndexError("first_parked_at must carry a timezone.")
    if now() - parked >= window:
        return ParkOutcome.DEAD_LETTER
    return ParkOutcome.PARK
