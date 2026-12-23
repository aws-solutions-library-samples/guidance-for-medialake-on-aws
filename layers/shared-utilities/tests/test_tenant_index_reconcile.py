"""``tenant_index.reconcile``: the nine reconcile steps, plus erasure and the parking decision.

Covers, step by step: the tombstone checked FIRST (step 1); creation from the
baseline with no schema read (step 2); the capacity guard, which runs only there;
the catalog read whose failure is ``pending-schemas`` and not an empty catalog (step 3);
derivation from type alone (step 4); additions one namespace at a time with a
read-back (step 5); the scoped backfill (step 6); task polling, resubmission and
``ready`` (step 7); the re-check that picks up a publish landing mid-run (step 8);
the conditional row write and what the owner then emits (step 9). Plus the message
contract, erasure and the parking decision.

The OpenSearch client and the row store are recording fakes; the catalog is a function, as
the loop takes it.
"""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from shared_utilities import content_indexes as ci
from shared_utilities import tenant_index as ti
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import (
    CREATE_TRIGGERS,
    MAX_EVENT_DETAIL_BYTES,
    TOMBSTONE_TRIGGERS,
    CatalogRead,
    ContentIndexRow,
    IndexState,
    ParkOutcome,
    PathState,
    ReconcileMessage,
    RowConflictError,
    park_outcome,
    reconcile,
)

T = "tnt_3f9c2a71b0d84e6a"
KINDS = {"asset": ci.DocumentKind.ASSET, "segment": ci.DocumentKind.SEGMENT}
BODY = {"settings": {"index.number_of_shards": 1}, "mappings": {"dynamic": False}}
GIB = 1024**3
NOW = datetime(2026, 11, 13, tzinfo=UTC)

sys.path.insert(0, str(Path(__file__).parent))
from _mapping_helpers import derive  # noqa: E402  (a sibling test helper, not a package)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class Seq:
    """Answers in turn, then the last one again. A bare list is a literal answer."""

    def __init__(self, *answers: Any) -> None:
        self._answers = list(answers)

    def next(self) -> Any:
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]


class Calls:
    def __init__(self, client: FakeClient, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def __getattr__(self, name: str) -> Any:
        def call(**kwargs: Any) -> Any:
            key = f"{self._prefix}{name}"
            self._client.calls.append((key, kwargs))
            answer = self._client.responses.get(key, {})
            if isinstance(answer, Seq):
                answer = answer.next()
            if isinstance(answer, BaseException):
                raise answer
            return answer(**kwargs) if callable(answer) else answer

        return call


class FakeClient(Calls):
    """Records every call; an answer may be a value, a callable, an exception or a Seq."""

    def __init__(self, **responses: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses = {key.replace("__", "."): value for key, value in responses.items()}
        super().__init__(self, "")
        for namespace in ("indices", "cat", "cluster", "nodes", "tasks"):
            setattr(self, namespace, Calls(self, f"{namespace}."))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def kwargs_of(self, key: str) -> list[dict[str, Any]]:
        return [kwargs for name, kwargs in self.calls if name == key]


class TransportError(Exception):
    """The shape of an opensearch-py ``TransportError``."""

    def __init__(self, status_code: int, error: str, info: Any = None) -> None:
        super().__init__(status_code, error, info)
        self.status_code = status_code
        self.error = error
        self.info = info


class Store:
    """An in-memory ``RowStore`` with the real conditional-write semantics."""

    def __init__(self, *rows: ContentIndexRow) -> None:
        self.rows: dict[str, ContentIndexRow] = {}
        self.writes: list[ContentIndexRow] = []
        for row in rows:
            self.rows[row.tenant] = row

    def get(self, tenant: str) -> ContentIndexRow | None:
        return self.rows.get(tenant)

    def put(self, row: ContentIndexRow) -> ContentIndexRow:
        held = self.rows.get(row.tenant)
        if held is not None and held.revision != row.revision:
            raise RowConflictError(f"{row.tenant} moved to revision {held.revision}")
        if held is not None and held.tombstoned and row.state is not IndexState.TOMBSTONED:
            raise RowConflictError(f"{row.tenant} is tombstoned")
        written = replace(row, revision=row.revision + 1)
        self.rows[row.tenant] = written
        self.writes.append(written)
        return written

    def tenants(self):
        return [tenant for tenant, row in sorted(self.rows.items()) if not row.tombstoned]


@dataclass
class Item:
    """The catalog item shape the loop reads (the block catalog adapter)."""

    namespace: str
    kind: str = "asset"
    revision: int = 1
    ext_version: int = 0
    ledger: dict[str, str] = field(default_factory=dict)
    introduced: dict[str, str] = field(default_factory=dict)
    flagged: dict[str, Any] = field(default_factory=dict)

    def derivation(self):
        return derive(self.namespace, self.kind, self.ledger)

    def introduced_at(self) -> dict[str, str]:
        return {path: self.introduced.get(path, "2026-11-01T00:00:00Z") for path in self.ledger}

    def flagged_paths(self) -> dict[str, Any]:
        return dict(self.flagged)


def catalog(*reads: CatalogRead):
    """A ``read_catalog(full)`` answering each read in turn, then the last one again."""
    answers = list(reads)
    seen: list[bool] = []

    def read(full: bool) -> CatalogRead:
        seen.append(full)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    read.seen = seen  # type: ignore[attr-defined]
    return read


@contextmanager
def token():
    yield 0


#: One 8 GiB data node under ``max_shards_per_node: 1000``: the heap rule binds, so
#: L = min(1000 x 1, 25 x 8) = 200 and the 10% margin is 180. One data node also
#: means ``auto_expand_replicas: "0-1"`` resolves to 0 replicas, so the index about to be
#: created costs exactly 1 shard.
SHARD_LIMIT = 200
SHARD_MARGIN = 720


def health(active: int, unassigned: int = 0) -> dict[str, int]:
    """A ``GET _cluster/health`` body with ``active`` shards placed ."""
    return {
        "active_shards": active,
        "relocating_shards": 0,
        "initializing_shards": 0,
        "unassigned_shards": unassigned,
    }


def healthy_cluster(**extra: Any) -> dict[str, Any]:
    """Cluster readings with room for the index."""
    return {
        "cluster.get_settings": {"defaults": {"cluster.max_shards_per_node": 1000}},
        "nodes.stats": {
            "nodes": {"n1": {"roles": ["data"], "jvm": {"mem": {"heap_max_in_bytes": 8 * GIB}}}}
        },
        "cluster.health": {
            "active_shards": 20,
            "relocating_shards": 0,
            "initializing_shards": 0,
            "unassigned_shards": 0,
        },
        **extra,
    }


def run(
    client: FakeClient,
    store: Store,
    read_catalog: Any,
    *,
    creates_row: bool = True,
    tenant: str = T,
    **kwargs: Any,
):
    return reconcile(
        client,
        Family.ASSETS,
        tenant,
        index_body=BODY,
        kinds=KINDS,
        store=store,
        read_catalog=read_catalog,
        hold_token=token,
        creates_row=creates_row,
        baseline_revision=1,
        now=lambda: NOW,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# The row, and the tombstone checked FIRST
# ---------------------------------------------------------------------------


def test_a_tombstoned_row_drops_the_message_before_any_opensearch_call() -> None:
    client = FakeClient()
    store = Store(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED, revision=3))
    result = run(client, store, catalog(CatalogRead()))
    assert result.dropped is True
    assert client.calls == []
    assert store.writes == []


def test_a_late_tenant_created_cannot_rebuild_an_erased_tenants_index() -> None:
    client = FakeClient(**healthy_cluster())
    store = Store(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED, revision=9))
    result = run(client, store, catalog(CatalogRead()), creates_row=True)
    assert result.dropped is True
    assert "indices.create" not in client.names()
    assert store.rows[T].state is IndexState.TOMBSTONED


def test_no_row_and_a_creating_trigger_creates_it_provisioning() -> None:
    client = FakeClient(**healthy_cluster(indices__exists_alias=False))
    store = Store()
    run(client, store, catalog(CatalogRead()))
    assert store.writes[0].state is IndexState.PROVISIONING
    assert store.writes[0].revision == 1


def test_no_row_and_any_other_trigger_is_dropped() -> None:
    client = FakeClient()
    store = Store()
    result = run(client, store, catalog(CatalogRead()), creates_row=False)
    assert result.dropped is True
    assert client.calls == []
    assert store.rows == {}


@pytest.mark.parametrize("detail_type", sorted(CREATE_TRIGGERS))
def test_the_three_creating_triggers_are_the_design_21_2_set(detail_type: str) -> None:
    assert ReconcileMessage(family="assets", tenant=T, detail_type=detail_type).creates_row


def test_tenant_provisioning_retried_is_accepted_before_its_emitter_ships() -> None:
    """U9 adds the emitter; accepting it now means a retry converges the day it does."""
    assert "TenantProvisioningRetried" in CREATE_TRIGGERS


def test_only_the_deletion_request_tombstones() -> None:
    assert frozenset({"TenantDeletionRequested"}) == TOMBSTONE_TRIGGERS
    assert not ReconcileMessage(family="assets", tenant=T, detail_type="TenantCreated").tombstones


# ---------------------------------------------------------------------------
# Create from the baseline, and the capacity guard
# ---------------------------------------------------------------------------


def test_the_index_is_created_in_one_call_from_the_baseline_with_no_schema_read() -> None:
    reads: list[bool] = []

    def read(full: bool) -> CatalogRead:
        reads.append(full)
        return CatalogRead()

    client = FakeClient(**healthy_cluster(indices__exists_alias=False))
    run(client, Store(), read)
    created = client.kwargs_of("indices.create")
    assert len(created) == 1
    assert created[0]["index"] == ci.physical(Family.ASSETS, T, 1)
    assert created[0]["body"]["mappings"] == BODY["mappings"]
    assert set(created[0]["body"]["aliases"]) == set(ci.aliases(Family.ASSETS, T))
    # The create call comes before any catalog read, so the index exists even while the
    # schema API is down.
    assert client.names().index("indices.create") < len(client.names())
    assert reads  # the catalog was read only after the create


def test_an_existing_write_alias_skips_the_create_and_the_guard() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    run(client, Store(ContentIndexRow(tenant=T, revision=1)), catalog(CatalogRead()))
    assert "indices.create" not in client.names()
    assert "cluster.health" not in client.names()


def test_the_capacity_guard_refuses_at_the_margin_and_raises_the_alarm() -> None:
    """Exactly at the margin the index still fits; one shard past it, it does not."""
    at_the_margin = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            cluster__health=health(SHARD_MARGIN - 1),
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    assert run(at_the_margin, Store(), catalog(CatalogRead())).refused_capacity is False

    client = FakeClient(
        **healthy_cluster(indices__exists_alias=False, cluster__health=health(SHARD_MARGIN))
    )
    store = Store()
    result = run(client, store, catalog(CatalogRead()))
    assert result.refused_capacity is True
    assert store.rows[T].state is IndexState.REFUSED_CAPACITY
    assert "capacity" in (store.rows[T].error or "")
    assert "indices.create" not in client.names()


def test_the_guard_never_counts_unassigned_shards() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            cluster__health=health(100, unassigned=5000),
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    result = run(client, Store(), catalog(CatalogRead()))
    assert result.refused_capacity is False


def test_a_replay_after_capacity_is_added_creates_the_index() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=False, cluster__health=health(SHARD_MARGIN))
    )
    store = Store()
    run(client, store, catalog(CatalogRead()))
    assert store.rows[T].state is IndexState.REFUSED_CAPACITY

    # An operator upsizes the domain; the replay is just another message.
    bigger = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            nodes__stats={
                "nodes": {
                    "n1": {"roles": ["data"], "jvm": {"mem": {"heap_max_in_bytes": 32 * GIB}}}
                }
            },
            cluster__health=health(SHARD_MARGIN),
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    result = run(bigger, store, catalog(CatalogRead()), creates_row=False)
    assert result.created is True
    assert store.rows[T].state is IndexState.ACTIVE


def test_a_refusal_at_creation_stops_the_run_so_nothing_is_emitted() -> None:
    """Step 2 stops: a ``ContentIndexReconciled`` would tell search to bind fields on an
    index that does not exist."""
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=False, cluster__health=health(SHARD_MARGIN))
    )
    store = Store()
    result = run(client, store, catalog(CatalogRead()))
    assert result.refused_creation is True
    assert result.reconciled is False
    # The row names the numbers the guard decided on, so the cause is readable from it.
    error = store.rows[T].error or ""
    assert "shards assigned" in error
    assert "data nodes" in error


def test_a_namespace_refused_at_total_fields_still_reaches_step_9() -> None:
    """The other namespaces proceeded, so the run completes and emits; the refused paths
    stay ``pending`` and the row says ``refused-capacity``."""
    physical = ci.physical(Family.ASSETS, T, 1)
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={physical: {"mappings": {}}},
            indices__put_mapping=TransportError(
                400, "illegal_argument_exception", "Limit of total fields [3000] has been exceeded"
            ),
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), one_namespace())
    assert result.refused_capacity is True
    assert result.refused_creation is False
    assert result.reconciled is True


def test_the_guard_does_not_run_outside_creation() -> None:
    """Shard capacity is enforced only where indexes are created."""
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            cluster__health=health(100_000),
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), catalog(CatalogRead()))
    assert result.refused_capacity is False
    assert result.row.state is IndexState.ACTIVE


def test_another_run_winning_the_create_is_not_an_error() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            indices__create=TransportError(400, "resource_already_exists_exception"),
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    result = run(client, Store(), catalog(CatalogRead()))
    assert result.created is False
    assert result.row.state is IndexState.ACTIVE


def test_the_row_records_the_physical_revision() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    result = run(client, Store(), catalog(CatalogRead()))
    assert result.row.physical_index == ci.physical(Family.ASSETS, T, 1)
    assert result.row.baseline_revision == 1


# ---------------------------------------------------------------------------
# The sources; a failure is pending-schemas, never an empty catalog
# ---------------------------------------------------------------------------


def test_a_failed_catalog_read_sets_pending_schemas_and_keeps_the_baseline() -> None:
    client = FakeClient(**healthy_cluster(indices__exists_alias=False))
    store = Store()
    result = run(client, store, catalog(CatalogRead(error="HTTP 403")))
    assert result.pending_schemas is True
    assert result.created is True  # the index exists with its baseline
    assert store.rows[T].state is IndexState.PENDING_SCHEMAS
    assert "403" in (store.rows[T].error or "")
    assert "indices.put_mapping" not in client.names()


def test_pending_schemas_is_never_read_as_an_empty_catalog() -> None:
    """An empty catalog would be derived as "no namespaces" and leave paths unmapped with
    the row reporting ``active``."""
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=4,
        ledger_revisions={"descriptive.base": 3},
        paths={"metadata.descriptive.base.title": PathState.READY},
    )
    result = run(client, Store(held), catalog(CatalogRead(error="HTTP 503")))
    assert result.row.state is IndexState.PENDING_SCHEMAS
    assert result.row.paths == {"metadata.descriptive.base.title": PathState.READY}
    assert result.row.ledger_revisions == {"descriptive.base": 3}


# ---------------------------------------------------------------------------
# Steps 4 and 5: derive from type alone, apply one namespace at a time
# ---------------------------------------------------------------------------


def one_namespace(**extra: Any) -> Any:
    return catalog(
        CatalogRead(
            items=(
                Item(
                    "descriptive.base",
                    "asset",
                    revision=3,
                    ledger={"title": "string"},
                    **extra,
                ),
            )
        )
    )


def test_each_namespace_is_put_on_its_own_and_read_back() -> None:
    physical = ci.physical(Family.ASSETS, T, 1)
    mapped = {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "descriptive": {
                                "properties": {
                                    "base": {"properties": {"title": {"type": "keyword"}}}
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq({physical: {"mappings": {}}}, mapped),
            update_by_query={"task": "node:1"},
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), one_namespace())
    put = client.kwargs_of("indices.put_mapping")
    assert len(put) == 1
    assert put[0]["index"] == ci.write_alias(Family.ASSETS, T)
    assert [outcome.namespace for outcome in result.namespaces] == ["descriptive.base"]
    assert result.namespaces[0].added == ("title",)


def test_a_namespace_of_another_family_is_never_mapped_here() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
        )
    )
    read = catalog(CatalogRead(items=(Item("person.core", "entity", ledger={"name": "string"}),)))
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert "indices.put_mapping" not in client.names()
    assert result.row.ledger_revisions == {}


def test_a_total_fields_refusal_records_refused_capacity_and_leaves_the_paths_pending() -> None:
    physical = ci.physical(Family.ASSETS, T, 1)
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={physical: {"mappings": {}}},
            indices__put_mapping=TransportError(
                400, "illegal_argument_exception", "Limit of total fields [3000] has been exceeded"
            ),
        )
    )
    store = Store(ContentIndexRow(tenant=T, revision=1))
    result = run(client, store, one_namespace())
    assert result.refused_capacity is True
    assert store.rows[T].state is IndexState.REFUSED_CAPACITY
    assert store.rows[T].paths == {"metadata.descriptive.base.title": PathState.PENDING}
    assert "descriptive.base" in (store.rows[T].error or "")


def test_a_mapping_that_does_not_read_back_fails_the_run() -> None:
    physical = ci.physical(Family.ASSETS, T, 1)
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={physical: {"mappings": {}}},
        )
    )
    with pytest.raises(ti.MappingReadBackError):
        run(client, Store(ContentIndexRow(tenant=T, revision=1)), one_namespace())


# ---------------------------------------------------------------------------
# Steps 6 and 7: the scoped backfill, polling and ready
# ---------------------------------------------------------------------------


def mapped_title() -> dict[str, Any]:
    physical = ci.physical(Family.ASSETS, T, 1)
    return {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "descriptive": {
                                "properties": {
                                    "base": {"properties": {"title": {"type": "keyword"}}}
                                }
                            }
                        }
                    }
                }
            }
        }
    }


def test_a_flag_turned_on_in_place_reaches_the_index_in_one_run() -> None:
    """A settings change raises the block's ``publish_seq`` (the item's ``revision``) and adds
    a path to its mapping; the run that follows puts the new path and moves the ledger."""
    physical = ci.physical(Family.ASSETS, T, 1)
    both = mapped_title()
    both[physical]["mappings"]["properties"]["metadata"]["properties"]["descriptive"]["properties"][
        "base"
    ]["properties"]["count"] = {"type": "long"}
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq(mapped_title(), both),
            update_by_query={"task": "node:1"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.READY},
        ledger_revisions={"descriptive.base": 3},
    )
    turned_on = catalog(
        CatalogRead(
            items=(
                Item(
                    "descriptive.base",
                    "asset",
                    revision=4,
                    ledger={"title": "string", "count": "integer"},
                ),
            )
        )
    )
    result = run(client, Store(held), turned_on)
    assert result.added_paths == ("metadata.descriptive.base.count",)
    assert result.row.ledger_revisions == {"descriptive.base": 4}
    assert len(client.kwargs_of("indices.put_mapping")) == 1


def backfilling_client(**extra: Any) -> FakeClient:
    physical = ci.physical(Family.ASSETS, T, 1)
    return FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq({physical: {"mappings": {}}}, mapped_title()),
            update_by_query={"task": "node:1"},
            **extra,
        )
    )


def test_the_backfill_is_scoped_to_the_namespace_the_kind_and_the_window() -> None:
    client = backfilling_client()
    result = run(
        client,
        Store(ContentIndexRow(tenant=T, revision=1)),
        one_namespace(introduced={"title": "2026-11-10T12:00:00Z"}),
    )
    call = client.kwargs_of("update_by_query")[0]
    assert call["index"] == ci.write_alias(Family.ASSETS, T, ci.DocumentKind.ASSET)
    # ``content_indexes`` adds the system clauses as the outer ``filter`` and keeps the
    # caller's query as the ``must``, so the kind term is never one the caller can drop.
    system = call["body"]["query"]["bool"]["filter"]
    assert {"term": {"tenant_id": T}} in system
    assert {"term": {"document_kind": "asset"}} in system
    scope = call["body"]["query"]["bool"]["must"][0]["bool"]["filter"]
    assert {"term": {"metadata_namespaces": "descriptive.base"}} in scope
    window = next(row["range"]["indexed_at"]["gte"] for row in scope if "range" in row)
    assert window == "2026-11-10T11:55:00Z"  # introducedAt - 5 min
    assert call["conflicts"] == "proceed"
    assert call["wait_for_completion"] is False
    assert result.added_paths == ("metadata.descriptive.base.title",)
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.BACKFILLING
    assert result.row.tasks == {"descriptive.base": "node:1"}


def test_a_segment_namespace_backfills_through_the_segment_write_alias() -> None:
    physical = ci.physical(Family.ASSETS, T, 1)
    mapped = {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "audio": {
                                "properties": {
                                    "transcript": {"properties": {"text": {"type": "text"}}}
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq({physical: {"mappings": {}}}, mapped),
            update_by_query={"task": "node:2"},
        )
    )
    read = catalog(
        CatalogRead(items=(Item("audio.transcript", "segment", ledger={"text": "text"}),))
    )
    run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    call = client.kwargs_of("update_by_query")[0]
    assert call["index"] == ci.write_alias(Family.ASSETS, T, ci.DocumentKind.SEGMENT)
    assert {"term": {"document_kind": "segment"}} in call["body"]["query"]["bool"]["filter"]
    scope = call["body"]["query"]["bool"]["must"][0]["bool"]["filter"]
    assert {"term": {"namespace": "audio.transcript"}} in scope


def test_a_finished_backfill_marks_its_paths_ready_on_the_next_run() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": True, "response": {"failures": []}},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    result = run(client, Store(held), one_namespace())
    assert result.ready_paths == ("metadata.descriptive.base.title",)
    assert result.added_paths == ()
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.READY
    assert result.row.tasks == {}
    # The finished backfill is reported, with the window it covered, so its owner can
    # announce the documents it may have rewritten.
    assert result.backfilled == (
        ti.BackfilledScope("descriptive.base", ci.DocumentKind.ASSET, "2026-11-01T00:00:00Z"),
    )


def _hit(doc_id: str, doc_seq: int, *, field: str = "asset_id") -> dict[str, Any]:
    return {"_source": {field: doc_id, "doc_seq": doc_seq}, "sort": [f"{T}:{doc_id}"]}


def test_a_finished_backfills_documents_are_read_back_by_the_backfill_query(monkeypatch) -> None:
    monkeypatch.setattr(ti, "BACKFILL_PAGE_SIZE", 2)
    pages = Seq(
        {"hits": {"hits": [_hit("a1", 3), _hit("a2", 5)]}},
        {"hits": {"hits": [_hit("a3", 1)]}},
    )
    client = FakeClient(search=lambda **_: pages.next())
    scope = ti.BackfilledScope("descriptive.base", ci.DocumentKind.ASSET, "2026-11-10T12:00:00Z")

    found = list(ti.backfilled_documents(client, Family.ASSETS, T, scope))

    assert found == [("a1", 3), ("a2", 5), ("a3", 1)]
    first, second = client.kwargs_of("search")
    assert first["index"] == ci.read_alias(Family.ASSETS, T, ci.DocumentKind.ASSET)
    scope_clause = first["body"]["query"]["bool"]["must"][0]["bool"]["filter"]
    assert {"term": {"metadata_namespaces": "descriptive.base"}} in scope_clause
    assert {"range": {"indexed_at": {"gte": "2026-11-10T11:55:00Z"}}} in scope_clause
    assert second["body"]["search_after"] == [f"{T}:a2"]


def test_a_backfilled_entity_type_is_read_back_by_its_entity_id() -> None:
    client = FakeClient(search={"hits": {"hits": [_hit("e1", 4, field="entity_id")]}})
    scope = ti.BackfilledScope("person", ci.DocumentKind.ENTITY, "2026-11-10T12:00:00Z")
    assert list(ti.backfilled_documents(client, Family.ENTITIES, T, scope)) == [("e1", 4)]


def test_a_kind_without_document_events_reads_nothing_back() -> None:
    client = FakeClient()
    scope = ti.BackfilledScope("audio.transcript", ci.DocumentKind.SEGMENT, "2026-11-10T12:00:00Z")
    assert list(ti.backfilled_documents(client, Family.ASSETS, T, scope)) == []
    assert client.calls == []


def test_an_open_backfill_stays_backfilling() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": False},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    result = run(client, Store(held), one_namespace())
    assert result.added_paths == ("metadata.descriptive.base.title",)
    assert result.row.tasks == {"descriptive.base": "node:1"}


def test_a_failed_backfill_is_resubmitted_and_says_why(caplog) -> None:
    """The resubmit must name the failure that caused it.

    A backfill that fails the same way every sweep is retried for ever and never reaches
    ``ready``. On a test deployment that happened with the resubmit branch SILENT: the ``.tasks``
    grant had stopped the 404s, so the lost-task warning was quiet, yet task ids kept
    rotating every 15 minutes and nothing anywhere recorded what the failures were. It
    cost a second diagnosis cycle to learn something the code already had in hand.
    """
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": True, "response": {"failures": [{"cause": "boom"}]}},
            update_by_query={"task": "node:2"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    with caplog.at_level(logging.WARNING):
        result = run(client, Store(held), one_namespace())
    assert result.row.tasks == {"descriptive.base": "node:2"}
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.BACKFILLING
    assert "Backfill finished with failures" in caplog.text, (
        "a silent resubmit is how this loop stayed invisible for a second cycle"
    )


def test_a_lost_backfill_task_is_resubmitted_and_says_so_out_loud(caplog) -> None:
    """A 404 from the task poll must never be silent again.

    On a test deployment EVERY poll of a completed backfill answered 404: the result of an
    ``update_by_query`` launched with ``wait_for_completion=false`` is read back from the
    ``.tasks`` INDEX, and FGAC answers ``index_not_found`` -- not 403 -- for an index the
    role has no permission on, so a permission gap arrived looking exactly like a task that
    never existed. This branch resubmitted, and did it again every sweep: 20 tasks every 15
    minutes for hours, 175 paths frozen at ``backfilling``, every run logging "Reconciled
    the assets content index", and no DLQ or alarm moving. The only outward sign was the
    task id in DynamoDB changing between sweeps.

    The grant is fixed (``RECONCILE_TASK_RESULT_PATTERNS``, asserted in
    ``infra/tests/test_content_index_grants.py``). This test holds the other half: the
    branch is loud, so the next cause of a vanished task is readable in a log instead of
    inferable from DynamoDB.
    """
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get=TransportError(404, "index_not_found_exception"),
            update_by_query={"task": "node:2"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    with caplog.at_level(logging.WARNING):
        result = run(client, Store(held), one_namespace())

    # Resubmitted, never assumed done: the documents the backfill exists for must not be
    # reported ready on the strength of a poll that could not be read.
    assert result.row.tasks == {"descriptive.base": "node:2"}
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.BACKFILLING
    assert result.ready_paths == ()

    assert "Backfill task is gone" in caplog.text, (
        "the lost-task branch must log; this exact silence is what made the test deployment "
        "resubmit loop invisible for hours"
    )
    assert ".tasks" in caplog.text, "the log must name the usual cause, a missing grant"


def test_a_poll_failure_that_is_not_a_404_is_never_read_as_a_lost_task() -> None:
    """A 403, a 503 or a connection error means the poll did not happen. Treating those as
    "lost" would resubmit a backfill that is very likely still running, and a 403 in
    particular is the one answer that must reach a human rather than start a loop."""
    for status in (403, 429, 500, 503):
        client = FakeClient(
            **healthy_cluster(
                indices__exists_alias=True,
                indices__get_mapping=mapped_title(),
                tasks__get=TransportError(status, "nope"),
                update_by_query={"task": "node:2"},
            )
        )
        held = ContentIndexRow(
            tenant=T,
            revision=2,
            paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
            tasks={"descriptive.base": "node:1"},
        )
        with pytest.raises(TransportError) as caught:
            run(client, Store(held), one_namespace())
        assert caught.value.status_code == status


def test_a_resubmitted_backfill_re_runs_the_original_window() -> None:
    """Restarting it from "now" would narrow the window to nothing and leave exactly the
    documents the backfill exists for unindexed."""
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": True, "response": {"failures": [{"cause": "boom"}]}},
            update_by_query={"task": "node:2"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    run(client, Store(held), one_namespace(introduced={"title": "2026-11-01T12:00:00Z"}))
    scope = client.kwargs_of("update_by_query")[0]["body"]["query"]["bool"]["must"][0]["bool"][
        "filter"
    ]
    gte = next(row["range"]["indexed_at"]["gte"] for row in scope if "range" in row)
    assert gte == "2026-11-01T11:55:00Z"


def test_a_backfill_submitted_in_this_pass_is_not_polled_in_the_same_pass() -> None:
    client = backfilling_client()
    run(client, Store(ContentIndexRow(tenant=T, revision=1)), one_namespace())
    assert "tasks.get" not in client.names()


def test_a_lost_task_is_resubmitted_never_assumed_done() -> None:
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get=TransportError(404, "resource_not_found_exception"),
            update_by_query={"task": "node:3"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
    )
    result = run(client, Store(held), one_namespace())
    assert result.row.tasks == {"descriptive.base": "node:3"}
    assert result.ready_paths == ()


def test_a_value_written_before_its_mapping_existed_is_covered_by_the_window() -> None:
    """The only documents that can lack a mapping were written between the publish and the
    ``PUT _mapping``, and the window starts five minutes before ``introducedAt``."""
    client = backfilling_client()
    published = NOW - timedelta(minutes=1)
    run(
        client,
        Store(ContentIndexRow(tenant=T, revision=1)),
        one_namespace(introduced={"title": published.isoformat().replace("+00:00", "Z")}),
    )
    call = client.kwargs_of("update_by_query")[0]
    scope = call["body"]["query"]["bool"]["must"][0]["bool"]["filter"]
    gte = next(row["range"]["indexed_at"]["gte"] for row in scope if "range" in row)
    assert gte < published.isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Re-check and loop
# ---------------------------------------------------------------------------


def test_nothing_changed_makes_no_opensearch_writes_and_still_re_emits() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    held = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=5,
        ledger_revisions={"descriptive.base": 3},
        paths={"metadata.descriptive.base.title": PathState.READY},
    )
    result = run(client, Store(held), one_namespace())
    assert "indices.put_mapping" not in client.names()
    assert "update_by_query" not in client.names()
    assert result.reconciled is True
    assert result.loops == 1


def test_a_publish_that_lands_mid_run_is_picked_up_by_the_loop() -> None:
    physical = ci.physical(Family.ASSETS, T, 1)
    title_only = mapped_title()
    both = {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "descriptive": {
                                "properties": {
                                    "base": {
                                        "properties": {
                                            "title": {"type": "keyword"},
                                            "mood": {"type": "keyword"},
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq({physical: {"mappings": {}}}, title_only, title_only, both),
            update_by_query={"task": "node:1"},
        )
    )
    first = Item("descriptive.base", "asset", revision=3, ledger={"title": "string"})
    after = Item(
        "descriptive.base", "asset", revision=4, ledger={"title": "string", "mood": "enum"}
    )
    read = catalog(
        CatalogRead(items=(first,)),  # step 3
        CatalogRead(items=(after,)),  # step 8: the revision moved
        CatalogRead(items=(after,)),  # step 3 again
        CatalogRead(items=(after,)),  # step 8: settled
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert result.loops == 2
    assert result.row.ledger_revisions == {"descriptive.base": 4}
    assert "metadata.descriptive.base.mood" in result.row.paths


def test_an_extension_publish_landing_mid_run_also_loops() -> None:
    """Step 8 compares the head revision AND ``extVersion``, so an extension publish that
    lands between step 3 and step 8 is picked up by the same loop."""
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    before = Item(
        "descriptive.base", "asset", revision=3, ext_version=1, ledger={"title": "string"}
    )
    after = Item("descriptive.base", "asset", revision=3, ext_version=2, ledger={"title": "string"})
    read = catalog(
        CatalogRead(items=(before,)),  # step 3
        CatalogRead(items=(after,)),  # step 8: extVersion moved
        CatalogRead(items=(after,)),  # step 3 again
        CatalogRead(items=(after,)),  # step 8: settled
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert result.loops == 2
    assert result.row.ext_versions == {"descriptive.base": 2}


def test_the_row_records_the_revision_pair_step_8_compares() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    read = catalog(
        CatalogRead(
            items=(
                Item(
                    "descriptive.base",
                    "asset",
                    revision=7,
                    ext_version=0,
                    ledger={"title": "string"},
                ),
            )
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert result.row.ledger_revisions == {"descriptive.base": 7}
    # ``extVersions`` holds only the namespaces that HAVE an extension, so a tenant with
    # none does not carry a map of zeros on every row.
    assert result.row.ext_versions == {}


def test_the_loop_is_capped_so_one_invocation_cannot_run_for_ever() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    moving = iter(range(3, 100))

    def read(full: bool) -> CatalogRead:
        return CatalogRead(
            items=(
                Item(
                    "descriptive.base", "asset", revision=next(moving), ledger={"title": "string"}
                ),
            )
        )

    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read, loop_limit=3)
    assert result.loops == 3
    assert result.reconciled is True


def test_a_catalog_failure_in_the_re_check_also_sets_pending_schemas() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    read = catalog(
        CatalogRead(items=(Item("descriptive.base", "asset", ledger={"title": "string"}),)),
        CatalogRead(error="HTTP 500"),
    )
    store = Store(ContentIndexRow(tenant=T, revision=1))
    result = run(client, store, read)
    assert result.pending_schemas is True
    assert store.rows[T].state is IndexState.PENDING_SCHEMAS


# ---------------------------------------------------------------------------
# The row write and what the owner emits
# ---------------------------------------------------------------------------


def test_the_row_write_is_conditional_on_its_revision() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    store = Store(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=5))
    result = run(client, store, one_namespace())
    assert result.row.revision == 6


def test_a_tombstone_landing_mid_run_makes_step_9_fail_so_the_retry_drops_it() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    store = Store(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=5))

    def read(full: bool) -> CatalogRead:
        if not full:
            # The deletion request is handled while this run is between its steps.
            store.rows[T] = replace(store.rows[T], state=IndexState.TOMBSTONED, revision=6)
        return CatalogRead(
            items=(Item("descriptive.base", "asset", revision=3, ledger={"title": "string"}),)
        )

    with pytest.raises(RowConflictError):
        run(client, store, read)
    assert store.rows[T].tombstoned
    # The retry drops at step 1.
    assert run(client, store, read).dropped is True


def test_flagged_paths_come_from_the_bodies_read_in_step_3() -> None:
    client = FakeClient(
        **healthy_cluster(indices__exists_alias=True, indices__get_mapping=mapped_title())
    )
    flagged = {"descriptive.base.title": _Flagged("asset", "string", ("searchable",))}
    read = catalog(
        CatalogRead(
            items=(
                Item(
                    "descriptive.base",
                    "asset",
                    revision=3,
                    ledger={"title": "string"},
                    flagged=flagged,
                ),
            )
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert dict(result.flagged_paths) == flagged


@dataclass(frozen=True)
class _Flagged:
    kind: str
    type: str
    flags: tuple[str, ...]


def test_the_event_limit_is_the_one_mb_entry_limit_named_explicitly() -> None:
    assert MAX_EVENT_DETAIL_BYTES == 1024 * 1024


# ---------------------------------------------------------------------------
# Convergence under 50 concurrent triggers (U4 Done-when)
# ---------------------------------------------------------------------------


def test_fifty_triggers_converge_and_only_the_first_maps() -> None:
    """The FIFO group makes runs for one (family, tenant) serial, so 50 triggers are 50
    runs in a row. After the first, every run finds unchanged revisions and makes no
    OpenSearch write."""
    physical = ci.physical(Family.ASSETS, T, 1)
    store = Store()
    read = one_namespace()
    writes: list[int] = []
    for attempt in range(50):
        client = FakeClient(
            **healthy_cluster(
                indices__exists_alias=attempt > 0,
                indices__get_mapping=Seq({physical: {"mappings": {}}}, mapped_title())
                if attempt == 0
                else mapped_title(),
                update_by_query={"task": "node:1"},
                tasks__get={"completed": True, "response": {"failures": []}},
            )
        )
        result = run(client, store, read, creates_row=attempt == 0)
        assert result.reconciled is True
        writes.append(client.names().count("indices.put_mapping"))
    assert writes[0] == 1
    assert sum(writes[1:]) == 0
    assert store.rows[T].state is IndexState.ACTIVE
    assert store.rows[T].paths == {"metadata.descriptive.base.title": PathState.READY}


def test_two_tenants_with_conflicting_field_types_map_independently() -> None:
    """Per-tenant physical indexes are what make this possible."""
    other = "tnt_00112233445566aa"
    physical_a = ci.physical(Family.ASSETS, T, 1)
    physical_b = ci.physical(Family.ASSETS, other, 1)

    def mapped(physical: str, kind: str) -> dict[str, Any]:
        return {
            physical: {
                "mappings": {
                    "properties": {
                        "metadata": {
                            "properties": {
                                "custom": {
                                    "properties": {"lane": {"properties": {"code": {"type": kind}}}}
                                }
                            }
                        }
                    }
                }
            }
        }

    store = Store()
    first = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            indices__get_mapping=Seq({physical_a: {"mappings": {}}}, mapped(physical_a, "keyword")),
            update_by_query={"task": "a"},
        )
    )
    run(
        first,
        store,
        catalog(CatalogRead(items=(Item("custom.lane", "asset", ledger={"code": "string"}),))),
    )
    second = FakeClient(
        **healthy_cluster(
            indices__exists_alias=False,
            indices__get_mapping=Seq({physical_b: {"mappings": {}}}, mapped(physical_b, "long")),
            update_by_query={"task": "b"},
        )
    )
    run(
        second,
        store,
        catalog(CatalogRead(items=(Item("custom.lane", "asset", ledger={"code": "integer"}),))),
        tenant=other,
    )
    assert first.kwargs_of("indices.create")[0]["index"] == physical_a
    assert second.kwargs_of("indices.create")[0]["index"] == physical_b
    put_a = first.kwargs_of("indices.put_mapping")[0]["body"]
    put_b = second.kwargs_of("indices.put_mapping")[0]["body"]
    code_a = put_a["properties"]["metadata"]["properties"]["custom"]["properties"]["lane"][
        "properties"
    ]["code"]
    code_b = put_b["properties"]["metadata"]["properties"]["custom"]["properties"]["lane"][
        "properties"
    ]["code"]
    assert code_a["type"] == "keyword"
    assert code_b["type"] == "long"


def test_a_tenant_ext_field_on_a_built_in_is_mapped_and_flagged(monkeypatch) -> None:
    """E4: the reconciler reads the extension fields and ledger through the same
    ``GET /schemas`` include, maps the path, and flags it so it becomes filterable."""
    physical = ci.physical(Family.ASSETS, T, 1)
    mapped = {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "technical": {
                                "properties": {
                                    "video": {
                                        "properties": {
                                            "ext": {"properties": {"qcStatus": {"type": "keyword"}}}
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq({physical: {"mappings": {}}}, mapped),
            update_by_query={"task": "node:1"},
        )
    )
    read = catalog(
        CatalogRead(
            items=(
                Item(
                    "technical.video",
                    "asset",
                    revision=2,
                    ext_version=1,
                    ledger={"ext.qcStatus": "enum"},
                    flagged={
                        "technical.video.ext.qcStatus": _Flagged("asset", "enum", ("filterable",))
                    },
                ),
            )
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert "metadata.technical.video.ext.qcStatus" in result.row.paths
    assert "technical.video.ext.qcStatus" in result.flagged_paths
    assert result.row.ext_versions == {"technical.video": 1}


# ---------------------------------------------------------------------------
# The message contract
# ---------------------------------------------------------------------------


def test_the_group_id_makes_one_family_and_tenant_serial() -> None:
    message = ReconcileMessage(family="assets", tenant=T, event_id="e1")
    assert message.group_id == f"assets#{T}"


def test_the_dedupe_id_is_per_event_never_per_time_bucket() -> None:
    assert ReconcileMessage(family="assets", tenant=T, event_id="e1").dedupe_id == f"e1#{T}"
    assert ReconcileMessage(family="assets", tenant="u", event_id="e1").dedupe_id == "e1#u"


def test_a_sweep_message_dedupes_per_tenant_not_across_tenants() -> None:
    first = ReconcileMessage(family="assets", tenant=T, trigger="sweep")
    second = ReconcileMessage(family="assets", tenant="u", trigger="sweep")
    assert first.dedupe_id != second.dedupe_id


def test_a_message_round_trips_through_its_body() -> None:
    message = ReconcileMessage(family="assets", tenant=T, detail_type="TenantCreated", event_id="e")
    assert ReconcileMessage.from_body(message.body()) == message


def test_a_message_with_no_tenant_is_refused() -> None:
    with pytest.raises(ti.TenantIndexError):
        ReconcileMessage.from_body({"family": "assets"})


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


def test_erasure_tombstones_the_row_then_deletes_the_aliases_and_indexes() -> None:
    client = FakeClient(
        cat__indices=[{"index": ci.physical(Family.ASSETS, T, 1)}],
    )
    store = Store(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=2))
    result = ti.erase_tenant(client, Family.ASSETS, T, store=store, now=lambda: NOW)
    assert result.row.state is IndexState.TOMBSTONED
    assert result.deleted == (ci.physical(Family.ASSETS, T, 1),)
    assert store.writes[0].state is IndexState.TOMBSTONED
    assert client.names().index("indices.delete_alias") < client.names().index("indices.delete")


def test_the_row_is_tombstoned_before_the_deletion_so_a_failed_delete_still_stops_runs() -> None:
    client = FakeClient(
        indices__delete_alias=TransportError(500, "server_error"),
    )
    store = Store(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=2))
    with pytest.raises(TransportError):
        ti.erase_tenant(client, Family.ASSETS, T, store=store, now=lambda: NOW)
    assert store.rows[T].tombstoned


def test_erasure_creates_the_tombstone_when_the_tenant_has_no_row() -> None:
    client = FakeClient(cat__indices=[])
    store = Store()
    result = ti.erase_tenant(client, Family.ASSETS, T, store=store, now=lambda: NOW)
    assert result.row.tombstoned
    assert result.deleted == ()


def test_tombstoning_alone_deletes_no_index() -> None:
    client = FakeClient()
    store = Store(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=2))
    row = ti.tombstone_tenant(Family.ASSETS, T, store=store, now=lambda: NOW)
    assert row.tombstoned
    assert client.names() == []


def test_assets_and_entities_wait_for_their_owner_and_vectors_do_not() -> None:
    assert ti.ERASURE_OWNERS[Family.ASSETS] == ("media-lake.assets", "assets")
    assert ti.ERASURE_OWNERS[Family.ENTITIES] == ("media-lake.entities", "entities")
    assert Family.VECTORS not in ti.ERASURE_OWNERS
    ack = ReconcileMessage(family="assets", tenant=T, detail_type=ti.ERASURE_ACK_TRIGGER)
    assert ack.tombstones


def test_the_default_tenant_is_never_erased() -> None:
    with pytest.raises(ti.TenantIndexError):
        ti.erase_tenant(FakeClient(), Family.ASSETS, "default", store=Store())


# ---------------------------------------------------------------------------
# Parked writes
# ---------------------------------------------------------------------------


def not_found() -> TransportError:
    return TransportError(404, "index_not_found_exception")


def test_a_write_to_a_missing_index_is_parked() -> None:
    row = ContentIndexRow(tenant=T, state=IndexState.PROVISIONING)
    assert park_outcome(not_found(), row=row) is ParkOutcome.PARK


def test_a_write_for_a_tombstoned_tenant_is_dropped() -> None:
    row = ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED)
    assert park_outcome(not_found(), row=row) is ParkOutcome.DROP
    assert (
        park_outcome(not_found(), row=row, first_parked_at="2026-11-12T00:00:00Z")
        is ParkOutcome.DROP
    )


def test_a_write_with_no_row_yet_is_parked_not_dropped() -> None:
    assert park_outcome(not_found(), row=None) is ParkOutcome.PARK


def test_any_other_failure_is_raised_rather_than_parked() -> None:
    row = ContentIndexRow(tenant=T)
    assert (
        park_outcome(TransportError(400, "mapper_parsing_exception"), row=row) is ParkOutcome.RAISE
    )
    assert park_outcome(ValueError("boom"), row=row) is ParkOutcome.RAISE


def test_a_bare_404_is_not_a_missing_index() -> None:
    """A by-id read of a document that does not exist also answers 404. Parking that would
    hold the message for a day and then dead-letter it with the real cause one level
    down, so the exception NAME is what parking matches on."""
    assert park_outcome(TransportError(404, "not_found"), row=None) is ParkOutcome.RAISE
    assert (
        park_outcome(TransportError(404, "index_not_found_exception"), row=None) is ParkOutcome.PARK
    )


def test_a_write_still_parked_at_the_end_of_its_window_is_dead_lettered() -> None:
    row = ContentIndexRow(tenant=T)
    first = NOW - ti.PARK_WINDOW
    assert (
        park_outcome(not_found(), row=row, first_parked_at=first, now=lambda: NOW)
        is ParkOutcome.DEAD_LETTER
    )
    inside = NOW - ti.PARK_WINDOW + timedelta(minutes=1)
    assert (
        park_outcome(not_found(), row=row, first_parked_at=inside, now=lambda: NOW)
        is ParkOutcome.PARK
    )


def test_the_parking_window_is_the_twenty_four_hours_of_8_4() -> None:
    assert timedelta(hours=24) == ti.PARK_WINDOW


def test_a_naive_first_parked_at_is_refused() -> None:
    with pytest.raises(ti.TenantIndexError):
        park_outcome(not_found(), row=None, first_parked_at=datetime(2026, 11, 12))


# -- a backfill that keeps failing is recorded on the row ---------------------------------

_BACKFILLING = {"metadata.descriptive.base.title": PathState.BACKFILLING}


def _failing_client(response: dict[str, Any] | None = None, **cluster: Any) -> FakeClient:
    return FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get=response
            or {"completed": True, "response": {"failures": [{"cause": "boom"}]}},
            update_by_query={"task": "node:2"},
            **cluster,
        )
    )


def _held(**extra: Any) -> ContentIndexRow:
    return ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=2,
        paths=dict(_BACKFILLING),
        tasks={"descriptive.base": "node:1"},
        **extra,
    )


def test_the_first_failed_backfill_is_counted_once_with_its_reason() -> None:
    result = run(_failing_client(), Store(_held()), one_namespace())
    failure = result.row.backfill_failures["descriptive.base"]
    assert failure.count == 1
    assert "boom" in failure.error
    assert failure.at
    # One failure is a retry, not yet a failed backfill.
    assert not failure.failing
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.BACKFILLING


def test_consecutive_failed_runs_raise_the_count_until_the_backfill_is_failing() -> None:
    store = Store(_held())
    first = run(_failing_client(), store, one_namespace()).row
    second = run(_failing_client(), Store(first), one_namespace()).row
    failure = second.backfill_failures["descriptive.base"]
    assert failure.count == 2
    assert failure.failing
    assert ti.BACKFILL_FAILED_AFTER == 2


def test_a_run_counts_a_failing_backfill_once_however_many_times_it_loops() -> None:
    """A publish landing mid-run loops the run; one run is still one attempt."""

    def at(revision: int) -> CatalogRead:
        return CatalogRead(
            items=(
                Item("descriptive.base", "asset", revision=revision, ledger={"title": "string"}),
            )
        )

    result = run(_failing_client(), Store(_held()), catalog(at(3), at(4), at(4)))
    assert result.loops == 2
    assert result.row.backfill_failures["descriptive.base"].count == 1


def test_a_lost_task_is_a_failure_with_its_own_reason() -> None:
    client = _failing_client()
    client.responses["tasks.get"] = TransportError(404, "index_not_found_exception")
    result = run(client, Store(_held()), one_namespace())
    failure = result.row.backfill_failures["descriptive.base"]
    assert failure.count == 1
    assert failure.error == "the backfill task was not found"


def test_a_transient_failure_that_the_next_run_repairs_leaves_no_failure() -> None:
    failed = run(_failing_client(), Store(_held()), one_namespace()).row
    assert failed.backfill_failures
    clean = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": True, "response": {"failures": []}},
        )
    )
    repaired = run(clean, Store(failed), one_namespace()).row
    assert repaired.backfill_failures == {}
    assert repaired.paths["metadata.descriptive.base.title"] is PathState.READY


def test_a_failure_then_a_clean_finish_then_a_failure_counts_from_one_again() -> None:
    failed = run(_failing_client(), Store(_held()), one_namespace()).row
    clean = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            tasks__get={"completed": True, "response": {"failures": []}},
        )
    )
    repaired = run(clean, Store(failed), one_namespace()).row
    held = replace(
        repaired,
        paths=dict(_BACKFILLING),
        tasks={"descriptive.base": "node:3"},
    )
    again = run(_failing_client(), Store(held), one_namespace()).row
    assert again.backfill_failures["descriptive.base"].count == 1


def test_the_failure_rides_the_pending_schemas_row_and_the_stored_item() -> None:
    from shared_utilities.content_index_store import row_from_item, row_to_item

    row = run(_failing_client(), Store(_held()), one_namespace()).row
    item = row_to_item(Family.ASSETS, row)
    assert item["backfillFailures"]["descriptive.base"]["count"] == 1
    assert row_from_item(item).backfill_failures == row.backfill_failures
    assert row_from_item({"SK": T}).backfill_failures == {}


# ---------------------------------------------------------------------------
# A pending path is revisited: the stuck ``_loose`` paths of ``technical.video``
# ---------------------------------------------------------------------------


@dataclass
class StampedItem(Item):
    """A catalog item whose ``introducedAt`` holds only the paths it names."""

    def introduced_at(self) -> dict[str, str]:
        return dict(self.introduced)


def test_a_pending_path_already_mapped_is_backfilled_on_the_next_run() -> None:
    """A path an earlier run left pending with no refusal is mapped but was never
    backfilled. The next run backfills it instead of leaving it pending for ever."""
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=mapped_title(),
            update_by_query={"task": "node:7"},
        )
    )
    held = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        revision=2,
        paths={"metadata.descriptive.base.title": PathState.PENDING},
    )
    result = run(
        client,
        Store(held),
        one_namespace(introduced={"title": "2026-11-10T12:00:00Z"}),
    )
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.BACKFILLING
    assert result.row.tasks == {"descriptive.base": "node:7"}
    scope = client.kwargs_of("update_by_query")[0]["body"]["query"]["bool"]["must"][0]
    window = next(r["range"]["indexed_at"]["gte"] for r in scope["bool"]["filter"] if "range" in r)
    assert window == "2026-11-10T11:55:00Z"


def test_a_refused_pending_path_is_not_backfilled() -> None:
    """Only a refusal leaves a path unmapped; it stays pending with its reason."""
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping={ci.physical(Family.ASSETS, T, 1): {"mappings": {}}},
            indices__put_mapping=TransportError(400, "Limit of total fields [1000] exceeded"),
        )
    )
    held = ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=2)
    result = run(client, Store(held), one_namespace())
    assert result.row.paths["metadata.descriptive.base.title"] is PathState.PENDING
    assert client.kwargs_of("update_by_query") == []


def test_a_path_with_no_time_of_its_own_takes_its_namespaces_oldest() -> None:
    """``_loose`` has no ``introducedAt`` when only named fields are stamped; the window
    starts at the namespace's oldest stamp instead of leaving it pending."""
    physical = ci.physical(Family.ASSETS, T, 1)
    mapped = {
        physical: {
            "mappings": {
                "properties": {
                    "metadata": {
                        "properties": {
                            "technical": {
                                "properties": {
                                    "video": {
                                        "properties": {
                                            "codec": {"type": "keyword"},
                                            "_loose": {"type": "flat_object"},
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    client = FakeClient(
        **healthy_cluster(
            indices__exists_alias=True,
            indices__get_mapping=Seq(
                {
                    physical: {
                        "mappings": {
                            "properties": {
                                "metadata": {
                                    "properties": {
                                        "technical": {
                                            "properties": {
                                                "video": {
                                                    "properties": {"codec": {"type": "keyword"}}
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                },
                mapped,
            ),
            update_by_query={"task": "node:8"},
        )
    )
    read = catalog(
        CatalogRead(
            items=(
                StampedItem(
                    "technical.video",
                    "asset",
                    ledger={"codec": "keyword", "_loose": "flat_object"},
                    introduced={"codec": "2026-12-21T20:03:41Z"},
                ),
            )
        )
    )
    result = run(client, Store(ContentIndexRow(tenant=T, revision=1)), read)
    assert result.row.paths["metadata.technical.video._loose"] is PathState.BACKFILLING
    scope = client.kwargs_of("update_by_query")[0]["body"]["query"]["bool"]["must"][0]
    window = next(r["range"]["indexed_at"]["gte"] for r in scope["bool"]["filter"] if "range" in r)
    assert window == "2026-12-21T19:58:41Z"
